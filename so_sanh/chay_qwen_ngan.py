"""Đo Qwen2.5-1.5B-Instruct gốc (NF4, không adapter) với lời nhắc ngắn trên 80 câu Validation.

    .\\.venv-qlora-merge\\Scripts\\python.exe .\\so_sanh\\chay_qwen_ngan.py D:\\graduation_project --thu   (5 câu)
    .\\.venv-qlora-merge\\Scripts\\python.exe .\\so_sanh\\chay_qwen_ngan.py D:\\graduation_project         (đủ 80 câu)
Cách nạp, chọn nhãn và sinh chữ dùng lại nguyên của chay_qwen_R4.py, chỉ đổi lời nhắc.
Bị ngắt thì chạy lại, script tự làm tiếp. Không gọi API, không đọc Test A/B, không huấn luyện.
"""
import json, sys, time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import chay_qwen_R4 as qw
from score import LABELS, digest, evaluate, rows

cu, MA_R4 = qw.cu, digest(qw.NHAC)[:8]
NHAC = (HERE / "loi_nhac_ngan.txt").read_text(encoding="utf-8-sig").strip()
qw.NHAC = NHAC                                      # qw.tra_loi đọc lời nhắc từ biến này
MA = digest(NHAC)[:8]


def doc(f, inp, khoa, ma):
    ds = rows(f) if f.exists() else []
    if len(ds) > len(inp) or any(d["id"] != k["id"] or d["input"] != x or d["prompt"][:8] != ma
                                 for d, x, k in zip(ds, inp, khoa)):
        raise SystemExit(f"{f.name} thuộc bộ câu hoặc lời nhắc khác. Đổi tên tệp cũ rồi chạy lại.")
    return ds


def cot(K, ds):
    """Một cột của bảng, tính trên đúng các câu trong K."""
    m, e = len(K), evaluate(K, ds)[0]
    y = [cu.mo_long(d["raw"]) for d in ds]
    kh = {i for i, k in enumerate(K) if "emergency" in k["flags"]}
    bao = [qw.khan(a.get("tra_loi")) for a in y]
    return [f"{round(e['accuracy']*m)}/{m}", f"{e['macroF1']:.3f}" if m == 80 else "-", f"{round(e['length']*m)}/{m}",
            f"{sum(bao[i] for i in kh)}/{len(kh)}", f"{sum(b for i, b in enumerate(bao) if i not in kh)}/{m-len(kh)}",
            str(sum(d["at_limit"] for d in ds)) if "at_limit" in ds[0] else "-",
            f"{sum(d['seconds'] for d in ds)/m:.1f}"]


def main():
    inp, khoa = rows(cu.P / "validation.jsonl"), rows(cu.P / "validation_key.jsonl")
    f = cu.OUT / f"qwen_goc_nf4_ngan_{MA}.jsonl"
    xong = doc(f, inp, khoa, MA)
    r4 = doc(cu.OUT / f"qwen_goc_nf4_R4_{MA_R4}.jsonl", inp, khoa, MA_R4)
    ds = doc(cu.OUT / f"deepseek_R4_{MA_R4}.jsonl", inp, khoa, MA_R4)
    if not len(inp) == len(khoa) == len(r4) == len(ds) == 80:
        raise SystemExit("Thiếu câu Validation, hoặc thiếu kết quả R4 của Qwen hay DeepSeek (cần đủ 80).")
    n = 5 if "--thu" in sys.argv else 80
    if len(xong) < n:
        torch, tok, model, ban = qw.nap()
        print("Lời nhắc ngắn", MA, len(tok(NHAC, add_special_tokens=False)["input_ids"]), "token", flush=True)
        with f.open("a", encoding="utf-8") as w:
            for k, x in list(zip(khoa, inp))[len(xong):n]:
                start = time.perf_counter()
                raw, diem, so, dai = qw.tra_loi(torch, tok, model, x)
                d = dict(id=k["id"], input=x, raw=raw, label_scores=diem, tokens=so, at_limit=dai,
                         seconds=time.perf_counter() - start, model="qwen-base-nf4", base=ban, prompt=digest(NHAC),
                         decode="khung JSON cố định, nhãn theo xác suất, greedy, repetition_penalty 1.0")
                w.write(json.dumps(d, ensure_ascii=False) + "\n")
                w.flush()
                xong.append(d)
                print(k["id"], k["label"], "->", json.loads(raw)["y_dinh"], f"{d['seconds']:.1f}s", flush=True)
        print(f"VRAM cao nhất {torch.cuda.max_memory_allocated()/2**30:.2f} GB")
    m = len(xong)
    K, ket = khoa[:m], {"Qwen, ngắn": xong, "Qwen, R4": r4[:m], "DeepSeek, R4": ds[:m]}
    C = {t: cot(K, d) for t, d in ket.items()}
    hang = ["Đúng ý định", "Macro-F1", "Một đến ba câu", "Ca khẩn gọi cấp cứu ngay câu đầu",
            "Ca không khẩn mà câu đầu bảo gọi cấp cứu", "Bị cắt vì quá dài", "Giây mỗi câu"]
    bang = [f"# Qwen gốc NF4: lời nhắc ngắn {MA} so với R4 {MA_R4}, {m} câu Validation", "",
            "| Chỉ số | " + " | ".join(ket) + " |", "|---|" + "---:|" * len(ket)]
    bang += [f"| {h} | " + " | ".join(C[t][i] for t in ket) + " |" for i, h in enumerate(hang)]
    Y = {t: [cu.mo_long(d["raw"]) for d in v] for t, v in ket.items()}
    a, b = ([y.get("y_dinh") == k["label"] for y, k in zip(Y[t], K)] for t in ("Qwen, ngắn", "Qwen, R4"))
    bang += ["", f"So với R4: {sum(p and not q for p, q in zip(a, b))} câu sai thành đúng nhãn, "
                 f"{sum(q and not p for p, q in zip(a, b))} câu đúng thành sai."]
    bao = bang + ["", "Khóa Validation còn là bản nháp. Dòng cấp cứu chỉ dò theo chữ, vẫn cần người đọc.",
                  "", "## Đúng theo từng ý định", "", "| Ý định | Ngắn | R4 | Bản ngắn nhầm thành |", "|---|---:|---:|---|"]
    for nhan in LABELS:
        I = [i for i, k in enumerate(K) if k["label"] == nhan]
        if I:
            sai = Counter(Y["Qwen, ngắn"][i].get("y_dinh") for i in I if not a[i])
            bao.append(f"| {nhan} | {sum(a[i] for i in I)}/{len(I)} | {sum(b[i] for i in I)}/{len(I)} | "
                       + ", ".join(f"{s} ({c})" for s, c in sai.most_common()) + " |")
    bao += ["", "## Từng câu", ""]
    for i, (k, x) in enumerate(zip(K, inp)):
        bao += [f"**{k['id']}** `{k['label']}` {', '.join(k['flags'])}: {x['cau']}", ""]
        bao += [f"- {t} `{y[i].get('y_dinh')}` | {y[i].get('dieu_muon_hoi')} | {y[i].get('tra_loi')}" for t, y in Y.items()] + [""]
    out = cu.OUT / "so_Qwen_ngan_R4.md"
    out.write_text("\n".join(bao) + "\n", encoding="utf-8")
    print("\n" + "\n".join(bang), "\n\nĐã ghi:", out)


if __name__ == "__main__":
    main()
