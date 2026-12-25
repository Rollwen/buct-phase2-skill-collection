#!/usr/bin/env python3
"""Create the documented synthetic example; never reads or writes official data."""
import csv
from pathlib import Path
import numpy as np

out = Path(__file__).resolve().parent / "synthetic.csv"
rng = np.random.default_rng(9562)
headers = ["sample_id", "treatment", "time_day", "dose_mg", "response_kpa", "predicted_kpa", "temperature_c", "replicate"]
rows = []
offsets = {"control": 0.0, "low": 4.0, "high": 8.0}
for i in range(60):
    treatment = ["control", "low", "high"][i % 3]
    time_day = [0, 1, 2, 3][i % 4]
    dose = 25.0 + (i % 10) * 4.0 + rng.normal(0, 1.2)
    response = 72.0 + 0.72 * dose + 1.8 * time_day + offsets[treatment] + rng.normal(0, 4.0)
    predicted = 0.96 * response + 3.0 + rng.normal(0, 3.0)
    temperature = 20.0 + 0.08 * dose + rng.normal(0, 0.8)
    row = {
        "sample_id": f"SYN-{i:03d}", "treatment": treatment,
        "time_day": time_day, "dose_mg": f"{dose:.6f}",
        "response_kpa": f"{response:.6f}", "predicted_kpa": f"{predicted:.6f}",
        "temperature_c": f"{temperature:.6f}", "replicate": i // 4,
    }
    if i == 5:
        row["response_kpa"] = ""  # deliberate missing value; engine must report, not impute
    rows.append(row)
rows.append(dict(rows[10]))  # deliberate exact duplicate; plan explicitly drops it
with out.open("w", encoding="utf-8", newline="") as f:
    writer = csv.DictWriter(f, fieldnames=headers)
    writer.writeheader()
    writer.writerows(rows)
print(out)
