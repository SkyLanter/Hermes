#!/usr/bin/env python3
"""Probe R2 S3 credentials from C:\hermes\calcpad\.env.r2 with a signed
ListObjectsV2 (SigV4, region auto). Stdlib only — no boto3/botocore needed.

Prints only the HTTP status and the bucket <Name>, never the keys.

Exit codes: 0 on HTTP 2xx, 1 on config error, 2 on non-2xx.
"""
import datetime
import hashlib
import hmac
import os
import sys
import urllib.error
import urllib.request

ENV_PATH = os.environ.get("CALCPAD_R2_ENV", r"C:\hermes\calcpad\.env.r2")


def load_env(path):
    env = {}
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            env[key.strip()] = value.strip().strip("'\"")
    return env


def sign(key, msg):
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def main():
    try:
        env = load_env(ENV_PATH)
        ak = env["R2_ACCESS_KEY_ID"]
        sk = env["R2_SECRET_ACCESS_KEY"]
        account = env["R2_ACCOUNT_ID"]
        bucket = env["R2_BUCKET_NAME"]
    except (OSError, KeyError) as exc:
        print(f"config error: {exc}")
        return 1

    host = f"{account}.r2.cloudflarestorage.com"
    region, service = "auto", "s3"
    now = datetime.datetime.now(datetime.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    datestamp = now.strftime("%Y%m%d")
    canonical_uri = f"/{bucket}"
    canonical_qs = "list-type=2&max-keys=1"
    payload_hash = hashlib.sha256(b"").hexdigest()
    headers = {"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    signed_headers = ";".join(sorted(headers))
    canonical_headers = "".join(f"{k}:{headers[k]}\n" for k in sorted(headers))
    creq = "\n".join(["GET", canonical_uri, canonical_qs, canonical_headers, signed_headers, payload_hash])
    scope = f"{datestamp}/{region}/{service}/aws4_request"
    sts = "\n".join([
        "AWS4-HMAC-SHA256",
        amz_date,
        scope,
        hashlib.sha256(creq.encode()).hexdigest(),
    ])
    k = sign(("AWS4" + sk).encode(), datestamp)
    k = sign(k, region)
    k = sign(k, service)
    k = sign(k, "aws4_request")
    signature = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
    auth = (
        f"AWS4-HMAC-SHA256 Credential={ak}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    url = f"https://{host}/{bucket}?{canonical_qs}"
    req = urllib.request.Request(url, headers={
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
        "Authorization": auth,
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read(400).decode(errors="replace")
            print("HTTP", resp.status)
            name = body.split("<Name>")[1].split("</Name>")[0] if "<Name>" in body else "?"
            print("bucket:", name)
            return 0
    except urllib.error.HTTPError as exc:
        print("HTTPError", exc.code)
        print(exc.read(400).decode(errors="replace"))
        return 2
    except OSError as exc:
        print("transport error:", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
