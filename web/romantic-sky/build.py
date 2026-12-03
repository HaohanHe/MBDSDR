# 把仓库已验证的天文引擎（MIT）与浪漫层拼成单文件 index.html。
# 不修改任何上游源文件；只读它们。
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "web" / "product" / "src"
HERE = pathlib.Path(__file__).resolve().parent

shell = (HERE / "shell.html").read_text(encoding="utf-8")
parts = {
    "__CATALOG__": (SRC / "12-sky-catalog.js").read_text(encoding="utf-8"),
    "__ASTRO__": (SRC / "14-astro-frame.js").read_text(encoding="utf-8"),
    "__CELESTIAL__": (SRC / "31-celestial.js").read_text(encoding="utf-8"),
    "__APP__": (HERE / "app.js").read_text(encoding="utf-8"),
    "__XR__": (HERE / "xr.js").read_text(encoding="utf-8"),
}
for k, v in parts.items():
    assert "</script" not in v.lower(), k
    shell = shell.replace(k, v)
out = ROOT / "index.html"
out.write_text(shell, encoding="utf-8")
print("built", out, out.stat().st_size, "bytes")