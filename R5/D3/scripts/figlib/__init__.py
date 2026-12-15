"""figlib: a small, auditable data -> figure pipeline for科研数据可视化 skills.

Modules:
    data     loading CSV/SQLite tables into a normalised record list + provenance
    stats    cleaning, duplicate handling, per-group summary, error definitions
    layout   small chart-type selection helper
    plotting matplotlib rendering (PNG + PDF), grayscale-safe palette
    qa       post-hoc verification by reading back PNG/PDF and marks.csv

Only the standard library + matplotlib/numpy/pandas/Pillow are required;
PyMuPDF is optional (PDF vector read-back falls back to text-only checks).
"""
