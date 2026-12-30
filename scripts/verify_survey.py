"""Compare the running isolated v2 service to the frozen R6 source fixture."""

import argparse
import hashlib
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

CONTRACT = Path(__file__).resolve().parents[1] / "contracts/survey"


def call(url, data=None, status=200):
    req = Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=12) as r:
            assert status == r.status
            return json.load(r)
    except HTTPError as e:
        assert e.code == status, e
        return json.load(e)


def verify(base, fixture):
    assert (
        hashlib.sha256(fixture.read_bytes()).hexdigest()
        == (CONTRACT / "response.sha256").read_text().strip()
    )
    assert call(base + "/v1/metadata")["contract_version"] == "wepppy-json-v1"
    assert call(base + "/v2/metadata") == json.loads(
        (CONTRACT / "metadata.json").read_bytes()
    )
    req = json.loads((CONTRACT / "request.json").read_bytes())
    url = base + "/v2/survey"
    for _ in range(2):
        assert call(url, json.dumps(req).encode()) == json.loads(fixture.read_bytes())
        req["mukeys"].reverse()
    for overrides, status, reason in [
        ({"mukeys": []}, 400, "invalid_request"),
        ({"mukeys": ["1", "1"]}, 400, "invalid_request"),
        ({"mukeys": ["+1"]}, 400, "invalid_request"),
        ({"mukeys": [61829]}, 400, "invalid_request"),
        ({"mukeys": list(map(str, range(1, 66)))}, 413, "batch_limit"),
        ({"release": "other"}, 409, "release_mismatch"),
        ({"dataset": "STATSGO2"}, 422, "unsupported_profile"),
        ({"profile": "other"}, 422, "unsupported_profile"),
        ({"extra": "x"}, 400, "invalid_request"),
    ]:
        assert call(url, json.dumps(req | overrides).encode(), status)["code"] == reason
    assert (
        call(url, b'{"mukeys":[],' + json.dumps(req).encode()[1:], 400)["code"]
        == "invalid_request"
    )
    print("v1 metadata, v2 metadata, two survey orders, ten rejected requests passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    verify(args.url, args.fixture)
