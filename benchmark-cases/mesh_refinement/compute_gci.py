import csv
import math
from pathlib import Path

base = Path(r"C:\Users\Dohyun\projects\starccm-connector\benchmark-cases\mesh_refinement")
with open(base / "mesh_refinement_summary.csv", newline="") as f:
    rows = list(csv.DictReader(f))

data = {}
for r in rows:
    lvl = r["level"]
    wrows = []
    with open(base / f"wake_centerline_{lvl}.csv", newline="") as wf:
        wr = csv.reader(wf)
        next(wr)
        for w in wr:
            wrows.append([float(x) for x in w])
    wrows.sort(key=lambda v: v[2])
    recirc = [v for v in wrows if v[0] < 0]
    last_neg = recirc[-1]
    idx = wrows.index(last_neg)
    nxt = wrows[idx + 1]
    x0, u0 = last_neg[2], last_neg[0]
    x1, u1 = nxt[2], nxt[0]
    lw_d = (x0 + (0.0 - u0) * (x1 - x0) / (u1 - u0)) - 0.5
    cp_base = 2.0 * wrows[0][1]
    d = {
        "scale": float(r["scale"]),
        "cells": int(r["cells"]),
        "iters": int(r["iterations"]),
        "Cd": float(r["Cd"]),
        "CdP": float(r["Cd_Pressure"]),
        "CdS": float(r["Cd_Shear"]),
        "Cl": float(r["Cl"]),
        "Lw_D": lw_d,
        "Cp_base": cp_base,
    }
    data[lvl] = d
    print(
        f"{lvl:6s}: N={d['cells']:6d}  iters={d['iters']:3d}  "
        f"Cd={d['Cd']:.6f}  CdP={d['CdP']:.6f}  CdS={d['CdS']:.6f}  "
        f"Cl={d['Cl']:+.2e}  Lw/D={lw_d:.4f}  Cp_base={cp_base:.4f}"
    )

# Grid 1 = fine, Grid 2 = medium, Grid 3 = coarse
N1, N2, N3 = data["fine"]["cells"], data["medium"]["cells"], data["coarse"]["cells"]
r21 = math.sqrt(N1 / N2)
r32 = math.sqrt(N2 / N3)
print(f"\nEffective 2D refinement ratios: r21 = {r21:.4f}, r32 = {r32:.4f}")


def gci_analysis(name, f1, f2, f3):
    e21 = f2 - f1
    e32 = f3 - f2
    print(f"\n--- {name} ---")
    print(f"f3 (coarse) = {f3:.6f}, f2 (medium) = {f2:.6f}, f1 (fine) = {f1:.6f}")
    print(f"e32 = {e32:+.6f}, e21 = {e21:+.6f}")
    if e21 == 0 or e32 == 0:
        print("Zero difference between grids.")
        return
    R = e21 / e32
    mode = "monotonic" if 0 < R < 1 else ("oscillatory" if R < 0 else "divergent")
    print(f"Convergence ratio R = e21/e32 = {R:.4f} ({mode})")
    ea21 = abs((f1 - f2) / f1) * 100.0
    ea32 = abs((f2 - f3) / f2) * 100.0
    if 0 < R < 1:
        s = 1.0 if (e32 / e21) > 0 else -1.0
        p = abs(math.log(abs(e32 / e21))) / math.log(r21)
        for _ in range(100):
            q = math.log((r21**p - s) / (r32**p - s))
            p = (1.0 / math.log(r21)) * abs(math.log(abs(e32 / e21)) + q)
        f_ext21 = (r21**p * f1 - f2) / (r21**p - 1.0)
        eext21 = abs((f_ext21 - f1) / f_ext21) * 100.0
        gci21 = (1.25 * ea21) / (r21**p - 1.0)
        gci32 = (1.25 * ea32) / (r32**p - 1.0)
        asymp = gci32 / (r21**p * gci21)
        print(f"Observed order p = {p:.3f}")
        print(f"Richardson extrapolated f_ext = {f_ext21:.6f}")
        print(f"ea21 = {ea21:.4f}%, e_ext21 = {eext21:.4f}%")
        print(f"GCI_21 (fine) = {gci21:.4f}%, GCI_32 (medium) = {gci32:.4f}%")
        print(f"Asymptotic ratio GCI32 / (r21^p * GCI21) = {asymp:.4f} (ideal ~ 1.0)")
    else:
        print(f"ea32 = {ea32:.4f}%, ea21 = {ea21:.4f}%")


for key in ["Cd", "CdP", "CdS", "Lw_D", "Cp_base"]:
    gci_analysis(key, data["fine"][key], data["medium"][key], data["coarse"][key])
