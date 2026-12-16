"""figlib: a small, auditable data -> figure pipeline for figure skills.

Modules:
    data     loading CSV/SQLite tables into a normalised record list + provenance
    stats    cleaning, duplicate handling, per-group summary, error definitions
    kit      matplotlib rendering for grouped comparisons, grayscale-safe palette
    kinds    box / histogram / heatmap rendering, marks and captions
    qa       post-hoc verification by reading back PNG/PDF and marks.csv

Only the standard library + matplotlib/Pillow are required;
PyMuPDF is optional (PDF vector read-back falls back to text-only checks).
"""
import sys
sys.dont_write_bytecode = True
