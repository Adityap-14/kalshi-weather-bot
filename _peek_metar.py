import glob, json, os
fs = glob.glob(r"C:\Reports\PurpleSalmon\metar\*")
print("files:", len(fs))
f = [x for x in fs if x.endswith("Austin.json")] or fs
f = f[0]
print("file:", os.path.basename(f))
d = json.load(open(f, encoding="utf-8"))
print("type:", type(d).__name__)
if isinstance(d, dict):
    print("top keys:", list(d.keys())[:6])
    k0 = list(d.keys())[0]
    print("sample key:", repr(k0), "->", str(d[k0])[:300])
elif isinstance(d, list):
    print("len:", len(d))
    print("sample[0]:", json.dumps(d[0])[:300] if d else None)
    print("sample[-1]:", json.dumps(d[-1])[:300] if d else None)
