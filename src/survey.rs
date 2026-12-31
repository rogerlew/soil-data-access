//! Closed SSURGO projection. Never accept SQL, table or field names from the client.
use super::{App, ConnectionTask, MAX_BYTES, MAX_ROWS};
use axum::{
    extract::{rejection::JsonRejection, State},
    http::StatusCode,
    response::{IntoResponse, Response},
    Json,
};
use futures_util::StreamExt;
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    sync::{Arc, LazyLock},
    time::Duration,
};
use tokio::time::timeout;
use tokio_postgres::{IsolationLevel, NoTls};

static META: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../contracts/survey/metadata.json")).unwrap()
});

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Request {
    dataset: String,
    release: String,
    profile: String,
    mukeys: Vec<String>,
}

#[derive(Debug, PartialEq)]
enum Error {
    Invalid,
    Large,
    Unsupported,
    Release,
    Unavailable,
}
impl From<tokio_postgres::Error> for Error {
    fn from(_: tokio_postgres::Error) -> Self {
        Self::Unavailable
    }
}
impl IntoResponse for Error {
    fn into_response(self) -> Response {
        let (status, code, message) = match self {
            Self::Invalid => (
                400,
                "invalid_request",
                "Expected a survey request with unique positive decimal MUKEY strings",
            ),
            Self::Large => (413, "batch_limit", "Split the survey batch"),
            Self::Unsupported => (
                422,
                "unsupported_profile",
                "Unsupported survey profile or dataset",
            ),
            Self::Release => (409, "release_mismatch", "Survey release changed"),
            Self::Unavailable => (503, "snapshot_unavailable", "Survey snapshot unavailable"),
        };
        (
            StatusCode::from_u16(status).unwrap(),
            Json(json!({"code":code,"message":message})),
        )
            .into_response()
    }
}

impl Request {
    fn validate(self) -> Result<BTreeSet<i64>, Error> {
        if self.dataset != META["dataset"] || self.profile != META["profile"] {
            return Err(Error::Unsupported);
        }
        if self.release != META["release"] {
            return Err(Error::Release);
        }
        if self.mukeys.len() > META["max_mukeys"].as_u64().unwrap() as usize {
            return Err(Error::Large);
        }
        if self.mukeys.is_empty() {
            return Err(Error::Invalid);
        }
        let mut keys = BTreeSet::new();
        for text in self.mukeys {
            let id = text.parse::<i64>().map_err(|_| Error::Invalid)?;
            if id <= 0 || text != id.to_string() || !keys.insert(id) {
                return Err(Error::Invalid);
            }
        }
        Ok(keys)
    }
}

async fn serve(app: &App, keys: Option<BTreeSet<i64>>) -> Result<Response, Error> {
    let (mut client, connection) = tokio_postgres::connect(&app.database_url, NoTls).await?;
    let _connection = ConnectionTask(tokio::spawn(async move {
        let _ = connection.await;
    }));
    let tx = client
        .build_transaction()
        .isolation_level(IsolationLevel::RepeatableRead)
        .read_only(true)
        .start()
        .await?;
    tx.batch_execute("SET LOCAL statement_timeout='5s'; SET LOCAL idle_in_transaction_session_timeout='5s'; SET LOCAL search_path=pg_catalog").await?;
    let digest = META["source_sha256"].as_str().unwrap();
    tx.query_one(
        "SELECT 1 FROM soil.survey_snapshot WHERE source_sha256=$1",
        &[&digest],
    )
    .await?;
    let Some(mut missing) = keys else {
        return Ok(Json(&*META).into_response());
    };
    let requested: Vec<_> = missing.iter().copied().collect();
    let params: [&(dyn tokio_postgres::types::ToSql + Sync); 1] = [&requested];
    let stream = tx
        .query_raw(
            "SELECT mukey,payload::text FROM soil.survey_unit WHERE mukey=ANY($1)",
            params,
        )
        .await?;
    futures_util::pin_mut!(stream);
    let mut tables = json!({});
    let mut counts = json!({});
    let specs = META["tables"].as_object().unwrap();
    for name in specs.keys() {
        tables[name] = json!([]);
    }
    let (mut bytes, mut rows) = (0, 0);
    while let Some(row) = stream.next().await {
        let row = row?;
        missing.remove(&row.get::<_, i64>(0));
        let text: &str = row.get(1);
        bytes += text.len();
        if bytes > MAX_BYTES {
            return Err(Error::Large);
        }
        let mut unit: Value = serde_json::from_str(text).map_err(|_| Error::Unavailable)?;
        for name in specs.keys() {
            let values = unit[name].as_array_mut().ok_or(Error::Unavailable)?;
            rows += values.len();
            if rows > MAX_ROWS {
                return Err(Error::Large);
            }
            tables[name].as_array_mut().unwrap().append(values);
        }
    }
    for (name, spec) in specs {
        let pk = spec["key"].as_str().unwrap();
        let items = tables[name].as_array_mut().unwrap();
        // IDs were produced from integer keys by the verified importer.
        items.sort_unstable_by_key(|v| v[pk].as_str().and_then(|s| s.parse::<u64>().ok()));
        if name == "legend" {
            items.dedup();
        }
        counts[name] = json!(items.len());
    }
    let mut body = json!({"dataset":META["dataset"],"release":META["release"],"profile":META["profile"],
       "missing":missing.iter().map(i64::to_string).collect::<Vec<_>>()});
    body["tables"] = tables;
    body["counts"] = counts;
    let out = serde_json::to_vec(&body).map_err(|_| Error::Unavailable)?;
    if out.len() > MAX_BYTES {
        return Err(Error::Large);
    }
    Ok((
        [(axum::http::header::CONTENT_TYPE, "application/json")],
        out,
    )
        .into_response())
}

async fn dispatch(app: Arc<App>, keys: Option<BTreeSet<i64>>) -> Result<Response, Error> {
    let _permit = app.slots.try_acquire().map_err(|_| Error::Unavailable)?;
    timeout(Duration::from_secs(8), serve(&app, keys))
        .await
        .map_err(|_| Error::Unavailable)?
}

pub async fn metadata(State(app): State<Arc<App>>) -> Response {
    dispatch(app, None).await.into_response()
}
pub async fn query(
    State(app): State<Arc<App>>,
    body: Result<Json<Request>, JsonRejection>,
) -> Response {
    let keys = match body
        .map_err(|e| {
            if e.status() == StatusCode::PAYLOAD_TOO_LARGE {
                Error::Large
            } else {
                Error::Invalid
            }
        })
        .and_then(|r| r.0.validate())
    {
        Ok(k) => k,
        Err(e) => return e.into_response(),
    };
    dispatch(app, Some(keys)).await.into_response()
}

#[cfg(test)]
mod tests {
    use super::*;
    const FIX: &str = include_str!("../contracts/survey/request.json");
    #[test]
    fn check_profile() {
        let make = || serde_json::from_str::<Request>(FIX).unwrap();
        assert_eq!(make().validate().unwrap().len(), 16);
        for bad in [
            vec![],
            vec!["01"],
            vec!["1", "1"],
            vec!["0"],
            vec!["+1"],
            vec!["1.0"],
        ] {
            let mut r = make();
            r.mukeys = bad.into_iter().map(str::to_owned).collect();
            assert_eq!(r.validate(), Err(Error::Invalid))
        }
        let mut r = make();
        r.mukeys = (1..=65).map(|x| x.to_string()).collect();
        assert_eq!(r.validate(), Err(Error::Large));
        let mut r = make();
        r.release.clear();
        assert_eq!(r.validate(), Err(Error::Release));
        let mut r = make();
        r.dataset = "STATSGO2".into();
        assert_eq!(r.validate(), Err(Error::Unsupported));
        for key in ["dataset", "unknown"] {
            assert!(serde_json::from_str::<Request>(&FIX.replacen(
                '{',
                &format!("{{\"{key}\":\"x\","),
                1
            ))
            .is_err());
        }
    }
}
