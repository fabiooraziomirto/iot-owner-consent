"""Copy generated macros, table bodies and figures into the paper's gen/ directory. Usage: export_to_paper.py ANALYSIS_OUT PAPER_GEN_DIR"""
import os, shutil, sys
src, dst = sys.argv[1], sys.argv[2]
import shutil; shutil.rmtree(dst, ignore_errors=True); os.makedirs(dst, exist_ok=True)   # gen/ holds generated files only
for name in ("macros.tex",): shutil.copy(os.path.join(src, name), os.path.join(dst, name))
for name in (os.path.join("model", "macros-model.tex"), "macros-model.tex"):      # v6: model evaluation macros
    if os.path.exists(os.path.join(src, name)): shutil.copy(os.path.join(src, name), os.path.join(dst, "macros-model.tex"))
for f in os.listdir(os.path.join(src, "tex")): shutil.copy(os.path.join(src, "tex", f), os.path.join(dst, f))
for f in os.listdir(src):
    if f.startswith("fig-") and f.endswith((".pdf", ".png")): shutil.copy(os.path.join(src, f), os.path.join(dst, f))
print("exported:", sorted(os.listdir(dst)))
