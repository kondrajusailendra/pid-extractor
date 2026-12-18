import json, urllib.request, uuid, sys

BASE = "http://127.0.0.1:8000"
from pathlib import Path
PDF = str(Path(__file__).resolve().parent.parent / "samples" / "sample_pid.pdf")
LIMIT = int(sys.argv[1]) if len(sys.argv) > 1 else 10


def call(method, path, data=None, headers=None, timeout=300):
    req = urllib.request.Request(BASE + path, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:600]


print("health", call("GET", "/api/health"))
b = uuid.uuid4().hex
body = (
    f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"sample.pdf\"\r\n"
    "Content-Type: application/pdf\r\n\r\n"
).encode() + open(PDF, "rb").read() + f"\r\n--{b}--\r\n".encode()
st, up = call("POST", "/api/documents", body, {"Content-Type": f"multipart/form-data; boundary={b}"})
print("upload", st, up)
doc = up["id"]
st, r = call("POST", f"/api/documents/{doc}/read?limit={LIMIT}")
print("read", st, r)
if st == 200:
    st, d = call("GET", f"/api/documents/{doc}")
    for s in d["symbols"]:
        rd = d["reads"].get(s["id"])
        if rd:
            print(s["id"], s["kind"], s["size"], "->", rd.get("tag"), rd.get("is_instrument"), rd.get("confidence"), rd.get("error", ""))
