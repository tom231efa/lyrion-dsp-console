"""Every text of the panel that is meant for translation, read out of its sources."""

import ast
import json
from pathlib import Path
import re

REPO = Path(__file__).resolve().parents[1]
APP = REPO / "web/dsp_app"
PLUGIN = REPO / "lms-plugin/HiFiDSPCaps"
CHINESE = re.compile(r"[\u2e80-\u303f\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]")
_JS = re.compile(r"""(?<![\w$.])tr\((['"])((?:\\.|(?!\1).)*)\1""")
_HTML = re.compile(r"\{\{(.+?)\}\}")
SHIPPED_KEYS = ("name", "vendor", "official_desc", "label")


def _python(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in ("tr", "N_", "RuleError") and node.args:
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                yield arg.value, node.lineno


def _script(path):
    text = path.read_text(encoding="utf-8")
    for match in _JS.finditer(text):
        yield ast.literal_eval(match[1] + match[2] + match[1]), text.count("\n", 0, match.start()) + 1


def _shipped(value):
    """Names and descriptions in the catalogue."""
    if isinstance(value, dict):
        for key, part in value.items():
            if key in SHIPPED_KEYS and isinstance(part, str) and re.search(r"[^\W\d_]", part):
                yield part
            else:
                yield from _shipped(part)
    elif isinstance(value, list):
        for part in value:
            yield from _shipped(part)


def server():
    """{text: where} of the server's messages."""
    rules = json.loads((REPO / "scripts/hifi_pipeline/effect_rules.json").read_text(encoding="utf-8"))
    return {**{rule["text"]: "effect_rules.json" for rule in rules["conflicts"] if "text" in rule},
            **{text: f"{p.name}:{line}" for p in (REPO / "scripts/hifi_pipeline/effect_rules.py", *sorted(APP.glob("*.py"))) for text, line in _python(p)}}


def page():
    """{text: where} of what the browser looks up itself."""
    return {text: f"{p.name}:{line}" for p in sorted((APP / "static").glob("*.js")) if p.name != "zh_CN.js" for text, line in _script(p)}


def page_code(*names):
    """These scripts of the page behind the rules, which the server puts ahead of them."""
    rules = (REPO / "scripts/hifi_pipeline/effect_rules.json").read_text(encoding="utf-8")
    return f"const RULES = {rules};\n" + "".join((APP / f"static/{name}.js").read_text(encoding="utf-8") for name in names)


def frame():
    """{text: where} of the page before its scripts run."""
    text = (APP / "static/index.html").read_text(encoding="utf-8")
    return {m[1]: f"index.html:{text.count(chr(10), 0, m.start()) + 1}" for m in _HTML.finditer(text)}


def shipped():
    """{text: where} of the effects and schemes as they come with the program."""
    catalog = json.loads((REPO / "configs/effects.json").read_text(encoding="utf-8"))
    out = {text: "effects.json" for text in _shipped(catalog)}
    for node in ast.walk(ast.parse((APP / "presets.py").read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "make_preset":
            out[node.args[0].value] = "presets.py"
    return out


def plugin_strings():
    """{key: {language: text}} of the plug-in, in the order of the file."""
    out = {}
    for line in (PLUGIN / "strings.txt").read_text(encoding="utf-8").splitlines():
        if line.startswith("\t"):
            lang, text = line[1:].split("\t")
            out[key][lang] = text
        elif line:
            key = line
            out[key] = {}
    return out
