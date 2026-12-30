"""Scrim Tokens (nur lokal): erzeugt static/scrimtokens-en.js aus i18n/st-en.txt + i18n/st-patterns.js.

Getrennt vom ScrimPass-Wörterbuch (i18n/en.txt -> static/i18n-en.js), damit nichts davon
auf scrimpass.com landet, solange Scrim Tokens nur eine lokale Vorschau ist.
Aufruf:  python3 i18n/st_build.py
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "static" / "scrimtokens-en.js"


def main():
    pairs, problems = {}, []
    for no, raw in enumerate((HERE / "st-en.txt").read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if " ||| " not in line:
            problems.append(f"Zeile {no}: kein ' ||| ' gefunden: {line[:60]}")
            continue
        de, en = (part.strip() for part in line.split(" ||| ", 1))
        de = " ".join(de.split())
        if de in pairs and pairs[de] != en:
            problems.append(f"Zeile {no}: doppelt mit anderer Übersetzung: {de[:60]}")
        pairs[de] = en
    if problems:
        print("\n".join(problems))
        sys.exit(1)
    pat = (HERE / "st-patterns.js").read_text(encoding="utf-8")
    js = (
        "/* AUTOMATISCH ERZEUGT aus i18n/st-en.txt + i18n/st-patterns.js – nicht von Hand bearbeiten.\n"
        "   Neu bauen: python3 i18n/st_build.py */\n"
        "(function () {\n"
        "  var d = window.SP_I18N_EN || (window.SP_I18N_EN = {});\n"
        "  var add = " + json.dumps(pairs, ensure_ascii=False, indent=0) + ";\n"
        "  for (var k in add) if (!Object.prototype.hasOwnProperty.call(d, k)) d[k] = add[k];\n"
        "  var P = window.SP_I18N_EN_PATTERNS || (window.SP_I18N_EN_PATTERNS = []);\n"
        "  var T = function (s) { return window.SP_I18N_T ? window.SP_I18N_T(s) : s; };\n"
        "  // vor die ScrimPass-Muster, sonst greift deren allgemeines „A · B“-Muster zuerst\n"
        "  Array.prototype.unshift.apply(P, " + pat.strip().rstrip(";") + ");\n"
        "})();\n"
    )
    OUT.write_text(js, encoding="utf-8")
    print(f"{len(pairs)} Einträge -> {OUT.relative_to(HERE.parent)}")


if __name__ == "__main__":
    main()
