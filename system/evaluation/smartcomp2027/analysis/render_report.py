"""Render REPORT.md from REPORT.tmpl.md: {{Name}} -> value of \\resName in results/analysis-ws/macros.tex. Fails if a macro is missing.
Usage: render_report.py [macros.tex] [template] [output]"""
import re, sys
mac_f = sys.argv[1] if len(sys.argv) > 1 else "results/analysis-ws/macros.tex"
tmpl = sys.argv[2] if len(sys.argv) > 2 else "REPORT.tmpl.md"
out = sys.argv[3] if len(sys.argv) > 3 else "REPORT.md"
mac = dict(re.findall(r"\\newcommand\{\\res([A-Za-z]+)\}\{(.*)\}", open(mac_f).read()))
plain = lambda v: v.replace("\\%", "%").replace("\\,", " ").replace("$", "").replace("\\", "")
text = open(tmpl).read(); missing = sorted({k for k in re.findall(r"\{\{([A-Za-z]+)\}\}", text) if k not in mac})
if missing: sys.exit("macros missing: " + ", ".join(missing))
open(out, "w").write(re.sub(r"\{\{([A-Za-z]+)\}\}", lambda m: plain(mac[m.group(1)]), text)); print("rendered", out)
