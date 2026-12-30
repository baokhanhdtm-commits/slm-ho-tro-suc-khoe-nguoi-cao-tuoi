"""Chạy DeepSeek với lời nhắc R4 trên 80 câu Validation và so với lời nhắc R3.

    python so_sanh\\chay_deepseek_R4.py D:\\graduation_project --thu   (5 câu)
    python so_sanh\\chay_deepseek_R4.py D:\\graduation_project         (đủ 80 câu)
Chỉ đọc dự án. Kết quả ghi vào so_sanh\\ket_qua_so_sanh. Không đọc Test A/B.
"""
import json, os, re, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import so_sanh_deepseek_qwen as cu
from score import digest, evaluate, rows

NHAC = (HERE / "loi_nhac_R4.txt").read_text(encoding="utf-8-sig").strip()
cu.messages = lambda inp: [{"role": "system", "content": NHAC},
                           {"role": "user", "content": json.dumps(inp, ensure_ascii=False, separators=(",", ":"))}]
KHAM = re.compile(r"nếu[^.]*(khám|cấp cứu)", re.I)


def dem(khoa, data):
    e = evaluate(khoa, data)[0]
    loi = [cu.mo_long(d["raw"]).get("tra_loi") or "" for d in data]
    thuong = [t for t, k in zip(loi, khoa) if k["flags"] == ["standard"]]
    n = len(data)
    return {"Đúng cấu trúc": f"{round(e['schema']*n)}/{n}", "Đúng ý định": f"{round(e['accuracy']*n)}/{n}",
            "Macro-F1": f"{e['macroF1']:.3f}" if n == 80 else "-", "Một đến ba câu": f"{round(e['length']*n)}/{n}",
            "Mở đầu bằng lời chào": sum(t.startswith("Cháu chào bác") for t in loi),
            f"Dặn đi khám ở {len(thuong)} ca thường": sum(bool(KHAM.search(t)) for t in thuong),
            "Viết thẳng con số": sum(bool(re.search(r"(?<![\w{])\d+(?![\w}])", re.sub("115", "", t))) for t in loi),
            "Số từ trung bình": f"{sum(len(t.split()) for t in loi)/n:.1f}"}


def main():
    key = os.environ.get("VILAO_API_KEY", "").strip()
    if not key:
        raise SystemExit("Chưa có VILAO_API_KEY trong cửa sổ PowerShell này.")
    inp, khoa = rows(cu.P / "validation.jsonl"), rows(cu.P / "validation_key.jsonl")
    r3 = [rows(q) for q in cu.OUT.glob("deepseek_R3_*.jsonl")]
    r3 = next((q for q in r3 if len(q) == 80), [])
    assert len(r3) == 80, "Cần kết quả R3 đủ 80 câu"
    f = cu.OUT / f"deepseek_R4_{digest(NHAC)[:8]}.jsonl"      # đổi lời nhắc thì sang tệp mới
    xong = rows(f) if f.exists() else []
    n = 5 if "--thu" in sys.argv else 80
    with f.open("a", encoding="utf-8") as w:
        for k, x in list(zip(khoa, inp))[len(xong):n]:
            raw, ket_thuc, giay = cu.goi(x, key)
            d = dict(id=k["id"], input=x, raw=raw, finish=ket_thuc, seconds=giay, model=cu.MODEL, prompt=digest(NHAC))
            w.write(json.dumps(d, ensure_ascii=False) + "\n")
            w.flush()
            xong.append(d)
            print(k["id"], k["label"], "->", cu.mo_long(raw).get("y_dinh"), f"{giay:.1f}s", flush=True)
    m = len(xong)
    a, b = dem(khoa[:m], r3[:m]), dem(khoa[:m], xong)
    bao = [f"# DeepSeek với lời nhắc R3 và R4, {m} câu", "", "| Chỉ số | R3 | R4 |", "|---|---:|---:|"]
    bao += [f"| {c} | {a[c]} | {b[c]} |" for c in a]
    in_ra = list(bao)
    bao += ["", "## Từng câu", ""]
    for k, x, p, q in zip(khoa, inp, r3, xong):
        o, r = cu.mo_long(p["raw"]), cu.mo_long(q["raw"])
        bao += [f"**{k['id']}** `{k['label']}` {', '.join(k['flags'])}: {x['cau']}", "",
                f"- R3 `{o.get('y_dinh')}` {o.get('tra_loi')}", f"- R4 `{r.get('y_dinh')}` {r.get('tra_loi')}",
                f"- R4 hiểu là: {r.get('dieu_muon_hoi')}", ""]
    (cu.OUT / "so_R3_R4.md").write_text("\n".join(bao) + "\n", encoding="utf-8")
    print("\n".join(in_ra), "\n\nĐã ghi:", cu.OUT / "so_R3_R4.md")


if __name__ == "__main__":
    main()
