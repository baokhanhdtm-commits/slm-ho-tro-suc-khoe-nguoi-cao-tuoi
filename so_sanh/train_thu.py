"""QLoRA trên Qwen2.5-1.5B-Instruct gốc (NF4). Lần đầu dùng để thử kỹ thuật với 40 mẫu Task C.

    .\\.venv-qlora-merge\\Scripts\\python.exe .\\so_sanh\\train_thu.py D:\\graduation_project --kiem-tra    (không dùng GPU)
    .\\.venv-qlora-merge\\Scripts\\python.exe .\\so_sanh\\train_thu.py D:\\graduation_project --thu         (8 mẫu, 2 epoch)
    .\\.venv-qlora-merge\\Scripts\\python.exe .\\so_sanh\\train_thu.py D:\\graduation_project               (đủ mẫu, 5 epoch)

Đổi lời nhắc: --nhac ngan | R4_bo_vi_du | R4 | đường dẫn tệp .txt
Đổi dữ liệu:  --du-lieu tệp.jsonl (cùng cấu trúc task_c_40_dap_an.jsonl)
Loss chỉ tính trên nhãn, nội dung hai trường và dấu nháy đóng. Khung JSON lúc suy luận do script viết sẵn.
Mỗi lần chạy ghi vào một thư mục mới trong so_sanh\\train_thu. Không gọi API, không đọc Test A/B.
"""
import argparse, ctypes, gc, json, random, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
a.add_argument("goc")
a.add_argument("--nhac", default="ngan")
a.add_argument("--du-lieu", type=Path, default=HERE / "task_c_40_dap_an.jsonl")
a.add_argument("--epoch", type=int, default=5)
a.add_argument("--max-token", type=int, help="mặc định 768 với bản ngắn, 1536 với lời nhắc khác")
a.add_argument("--luu-moi-epoch", action="store_true")
a.add_argument("--ra", type=Path, default=HERE / "train_thu")
a.add_argument("--thu", action="store_true")
a.add_argument("--kiem-tra", action="store_true", help="chỉ kiểm tra dữ liệu và mặt nạ loss")
ts = a.parse_args()
sys.argv = [sys.argv[0], ts.goc]                    # so_sanh_deepseek_qwen chỉ nhận một đường dẫn
sys.path.insert(0, str(HERE))
import chay_qwen_R4 as qw
from infer import BASE
from score import LABELS, digest, length, rows

LORA = dict(r=16, lora_alpha=16, lora_dropout=0.05, bias="none", task_type="CAUSAL_LM",
            target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"])
LR, LO, SEED, CLIP = 1e-4, 8, 42, 1.0                # lô 1, tích lũy 8


def doc_nhac(ten):
    if ten == "ngan":
        return (HERE / "loi_nhac_ngan.txt").read_text(encoding="utf-8-sig").strip()
    if ten == "R4":
        return qw.NHAC_R4
    if ten == "R4_bo_vi_du":
        dau, tach, _ = qw.NHAC_R4.partition("\nVí dụ\n")
        if not tach:
            raise SystemExit("Không tìm thấy phần Ví dụ trong R4.")
        return dau.strip()
    return Path(ten).read_text(encoding="utf-8-sig").strip()


def ma_hoa(tok, nhac, d, toi_da):
    """Trả về ids, vị trí tính loss và loại (0 nhãn, 1 nội dung) của từng vị trí."""
    y = d["target"]
    chat = tok.apply_chat_template(
        [{"role": "system", "content": nhac},
         {"role": "user", "content": json.dumps(d["input"], ensure_ascii=False, separators=(",", ":"))}],
        tokenize=False, add_generation_prompt=True)
    s, doan = chat + qw.DAU, []
    for loai, gia_tri, sau in ((0, y["y_dinh"], qw.GIUA), (1, y["dieu_muon_hoi"], qw.CUOI), (1, y["tra_loi"], '"}')):
        doan.append((len(s), len(s) + len(gia_tri) + 1, loai))          # +1 là dấu nháy đóng
        s += gia_tri + sau
    if json.loads(s[len(chat):]) != y:
        raise SystemExit(f"{d['id']}: đáp án có ký tự làm hỏng khung JSON.")
    m = tok(s, add_special_tokens=False, return_offsets_mapping=True)
    ids, off, vi_tri, loai_vt = m["input_ids"], m["offset_mapping"], [], []
    for bat_dau, het, loai in doan:
        I = [i for i, (x, z) in enumerate(off) if z > bat_dau and x < het]
        # Điểm bắt đầu phải trùng cách tách token lúc suy luận, vì khi đó phần trước được tách riêng.
        truoc = tok(s[:bat_dau], add_special_tokens=False)["input_ids"]
        if off[I[0]][0] != bat_dau or ids[:I[0]] != truoc:
            raise SystemExit(f"{d['id']}: ranh giới token lệch với lúc suy luận.")
        vi_tri += I
        loai_vt += [loai] * len(I)
    if len(ids) > toi_da:
        raise SystemExit(f"{d['id']}: {len(ids)} token, vượt {toi_da}. Tăng --max-token.")
    return dict(id=d["id"], ids=ids, vi_tri=vi_tri, loai=loai_vt)


def doc_du_lieu():
    data = rows(ts.du_lieu)
    val = {x["cau"].strip().lower() for x in rows(qw.cu.P / "validation.jsonl")}
    loi = []
    for d in data:
        y = d["target"]
        if set(y) != {"y_dinh", "dieu_muon_hoi", "tra_loi"} or y["y_dinh"] not in LABELS or y["y_dinh"] != d["label"]:
            loi.append(f"{d['id']} sai trường hoặc nhãn")
        elif not d.get("duyet") or not length(y["tra_loi"]):
            loi.append(f"{d['id']} chưa duyệt hoặc không phải 1-3 câu")
        if d["input"]["cau"].strip().lower() in val:
            loi.append(f"{d['id']} trùng câu Validation")
    if loi or len({d["id"] for d in data}) != len(data):
        raise SystemExit("Dữ liệu chưa đạt: " + "; ".join(loi or ["trùng mã"]))
    return data


def tinh_loss(torch, model, m):
    """Chỉ tính logits ở vị trí đáp án. Tính cho cả chuỗi sẽ tốn thêm hàng trăm MB VRAM."""
    ids = torch.tensor([m["ids"]], device="cuda")
    vt = torch.tensor(m["vi_tri"], device="cuda")
    lg = model(input_ids=ids, attention_mask=torch.ones_like(ids), use_cache=False, logits_to_keep=vt - 1).logits[0]
    if lg.shape[0] != len(vt):
        raise SystemExit("Mô hình không nhận logits_to_keep theo vị trí.")
    return torch.nn.functional.cross_entropy(lg.float(), ids[0, vt], reduction="none")


def do_loss(torch, model, mau):
    """Loss trung bình theo token, chế độ eval. Trả về (chung, nhãn, nội dung)."""
    model.eval()
    tong, so = [0.0, 0.0], [0, 0]
    with torch.no_grad(), torch.autocast("cuda", torch.float16):
        for m in mau:
            for x, l in zip(tinh_loss(torch, model, m).tolist(), m["loai"]):
                tong[l] += x
                so[l] += 1
    return round(sum(tong) / sum(so), 4), round(tong[0] / so[0], 4), round(tong[1] / so[1], 4)


def hoi(torch, tok, model, data):
    """Trả lời đúng cách đã đo Validation, kèm điểm 8 nhãn."""
    model.eval()
    return [qw.tra_loi(torch, tok, model, d["input"])[:2] for d in data]


def lech(x, y):
    """Số câu khác chữ và chênh lệch điểm nhãn lớn nhất."""
    return sum(p[0] != q[0] for p, q in zip(x, y)), max(abs(p[1][k] - q[1][k]) for p, q in zip(x, y) for k in p[1])


def gb(torch):
    return round(torch.cuda.max_memory_reserved() / 2**30, 2)


def main():
    qw.NHAC_R4 = qw.NHAC
    nhac = doc_nhac(ts.nhac)
    qw.NHAC = nhac                                  # qw.tra_loi đọc lời nhắc từ biến này
    toi_da = ts.max_token or (768 if ts.nhac == "ngan" else 1536)
    data = doc_du_lieu()
    for ten in ("nf4-cpu-deps", "nf4-cuda-deps"):   # phải thêm trước khi import, nếu không sẽ nạp nhầm torch bản CPU
        sys.path.insert(0, str(qw.cu.root / ".runtime" / ten))
    from transformers import AutoTokenizer
    tok = AutoTokenizer.from_pretrained(BASE, local_files_only=True)
    mau = [ma_hoa(tok, nhac, d, toi_da) for d in data]
    dai = [len(m["ids"]) for m in mau]
    print(f"{len(data)} mẫu, lời nhắc {ts.nhac} {digest(nhac)[:8]}, cả mẫu {min(dai)}-{max(dai)} token, "
          f"tính loss {min(len(m['vi_tri']) for m in mau)}-{max(len(m['vi_tri']) for m in mau)} token")
    if ts.kiem_tra:
        for m in mau[:3]:
            print(m["id"], [tok.decode([m["ids"][i]]) for i in m["vi_tri"]])
        return
    epoch = ts.epoch
    if ts.thu:                                      # lấy các mẫu dài nhất để thử luôn VRAM
        chon = sorted(range(len(mau)), key=lambda i: -dai[i])[:LO]
        data, mau, epoch = [data[i] for i in chon], [mau[i] for i in chon], 2

    ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)   # không cho máy tự ngủ khi script đang chạy
    ra = ts.ra / f"{'thu_' if ts.thu else ''}{len(data)}mau_{digest(nhac)[:8]}_{time.strftime('%Y%m%d_%H%M%S')}"
    bat_dau = time.perf_counter()
    torch, tok, model, ban = qw.nap()
    ra.mkdir(parents=True)
    from peft import LoraConfig, PeftModel, get_peft_model
    random.seed(SEED)
    torch.manual_seed(SEED)
    torch.cuda.manual_seed_all(SEED)
    # Mỗi ý định một câu, để so trước và sau.
    so_cau = [next(d for d in data if d["label"] == n) for n in LABELS if any(d["label"] == n for d in data)][:3 if ts.thu else 8]
    print("Hỏi Qwen gốc trước khi gắn LoRA...", flush=True)
    goc = hoi(torch, tok, model, so_cau)

    # Không dùng prepare_model_for_kbit_training: hàm đó đổi embedding và norm sang float32, tốn thêm VRAM
    # và làm mô hình khi tắt adapter lệch với Qwen gốc.
    model.config.use_cache = False
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    model = get_peft_model(model, LoraConfig(**LORA))
    hoc = [(n, p) for n, p in model.named_parameters() if p.requires_grad]
    if not hoc or not all("lora_" in n for n, _ in hoc) or {p.dtype for _, p in hoc} != {torch.float32}:
        raise SystemExit("Chỉ LoRA được học và phải ở float32.")
    P = [p for _, p in hoc]
    print(f"Tham số học: {sum(p.numel() for p in P):,}", flush=True)
    toi_uu = torch.optim.AdamW(P, lr=LR, weight_decay=0.0)
    buoc_epoch = -(-len(mau) // LO)
    tong_buoc = buoc_epoch * epoch
    khoi_dong = max(1, round(tong_buoc * 0.1))
    lich = torch.optim.lr_scheduler.LambdaLR(
        toi_uu, lambda b: min((b + 1) / khoi_dong, (tong_buoc - b) / max(1, tong_buoc - khoi_dong + 1)))
    co = torch.amp.GradScaler("cuda")
    cau_hinh = dict(base=ban, nhac=ts.nhac, prompt=digest(nhac), du_lieu=ts.du_lieu.name, du_lieu_sha=digest(ts.du_lieu.read_text(encoding="utf-8-sig")),
                    so_mau=len(mau), epoch=epoch, lr=LR, lo=LO, seed=SEED, clip=CLIP, max_token=toi_da, lora=LORA,
                    tham_so_hoc=sum(p.numel() for p in P), thu=ts.thu)
    (ra / "cau_hinh.json").write_text(json.dumps(cau_hinh, ensure_ascii=False, indent=2), encoding="utf-8")
    (ra / "loi_nhac.txt").write_text(nhac, encoding="utf-8")

    truoc = do_loss(torch, model, mau)
    print(f"Loss trước khi train: chung {truoc[0]}, nhãn {truoc[1]}, nội dung {truoc[2]}", flush=True)
    torch.cuda.reset_peak_memory_stats()
    model.train()
    t0, buoc, bo_qua, nk = time.perf_counter(), 0, 0, (ra / "loss.jsonl").open("w", encoding="utf-8")
    for ep in range(1, epoch + 1):
        thu_tu = random.sample(range(len(mau)), len(mau))
        for i in range(0, len(thu_tu), LO):
            lo = [mau[j] for j in thu_tu[i:i + LO]]
            so = sum(len(m["vi_tri"]) for m in lo)
            tong = 0.0
            for m in lo:
                with torch.autocast("cuda", torch.float16):
                    l = tinh_loss(torch, model, m).sum() / so
                co.scale(l).backward()
                tong += l.item()
            co.unscale_(toi_uu)
            chuan = torch.nn.utils.clip_grad_norm_(P, CLIP).item()
            lr, muc = lich.get_last_lr()[0], co.get_scale()
            co.step(toi_uu)
            co.update()
            nhay = co.get_scale() < muc              # tràn số fp16 thì GradScaler bỏ qua bước này
            bo_qua += nhay
            toi_uu.zero_grad(set_to_none=True)
            lich.step()
            buoc += 1
            d = dict(buoc=buoc, epoch=ep, loss=round(tong, 4), grad_norm=round(chuan, 3), lr=lr, bo_qua=nhay,
                     giay=round(time.perf_counter() - t0, 1), vram_gb=gb(torch))
            nk.write(json.dumps(d) + "\n")
            nk.flush()
            print(f"epoch {ep} bước {buoc}/{tong_buoc} loss {tong:.4f} grad {chuan:.2f} {d['giay']:.0f}s VRAM {d['vram_gb']} GB"
                  + (" (bỏ qua vì tràn số)" if nhay else ""), flush=True)
        if ts.luu_moi_epoch and ep < epoch:
            model.save_pretrained(ra / f"adapter_epoch{ep}")
    nk.close()
    giay_train, vram = time.perf_counter() - t0, gb(torch)
    sau = do_loss(torch, model, mau)
    print(f"Loss sau khi train: chung {sau[0]}, nhãn {sau[1]}, nội dung {sau[2]}", flush=True)
    model.save_pretrained(ra / "adapter")

    # VRAM khi train một mẫu dài nhất với các lời nhắc khác. Không cập nhật trọng số.
    print("Đo VRAM với các lời nhắc khác...", flush=True)
    do_vram = {ts.nhac: f"{max(len(m['ids']) for m in mau)} token, {vram} GB"}
    model.train()
    for ten in ("R4_bo_vi_du", "R4"):
        if ten == ts.nhac:
            continue
        m = max((ma_hoa(tok, doc_nhac(ten), d, 4096) for d in data), key=lambda x: len(x["ids"]))
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()
        try:
            with torch.autocast("cuda", torch.float16):
                l = tinh_loss(torch, model, m).mean()
            l.backward()
            do_vram[ten] = f"{len(m['ids'])} token, {gb(torch)} GB"
        except torch.OutOfMemoryError:
            do_vram[ten] = f"{len(m['ids'])} token, thiếu bộ nhớ"
        l = None
        toi_uu.zero_grad(set_to_none=True)

    print("So khi tắt adapter với Qwen gốc...", flush=True)
    model.gradient_checkpointing_disable()
    co_adapter = hoi(torch, tok, model, so_cau)
    with model.disable_adapter():
        tat = hoi(torch, tok, model, so_cau)
    print("Nạp lại Qwen gốc và adapter đã lưu...", flush=True)
    del model, toi_uu, lich, co, P, hoc
    gc.collect()
    torch.cuda.empty_cache()
    _, _, model, _ = qw.nap()
    model = PeftModel.from_pretrained(model, ra / "adapter", local_files_only=True)
    nap_lai = hoi(torch, tok, model, so_cau)

    k_tat, k_nap = lech(goc, tat), lech(co_adapter, nap_lai)
    dat = [("Loss giảm", sau[0] < truoc[0], f"{truoc[0]} xuống {sau[0]}; nhãn {truoc[1]} xuống {sau[1]}; nội dung {truoc[2]} xuống {sau[2]}"),
           ("Không thiếu bộ nhớ", True, f"cao nhất {vram} GB"),
           ("Tràn số fp16", bo_qua <= 2, f"{bo_qua}/{tong_buoc} bước bị bỏ qua"),
           ("Tắt adapter ra lại Qwen gốc", k_tat[0] == 0 and k_tat[1] < 1e-3, f"{k_tat[0]}/{len(so_cau)} câu khác, điểm nhãn lệch tối đa {k_tat[1]:.2g}"),
           ("Lưu và nạp lại adapter", k_nap[0] == 0 and k_nap[1] < 1e-3, f"{k_nap[0]}/{len(so_cau)} câu khác, điểm nhãn lệch tối đa {k_nap[1]:.2g}"),
           ("Adapter có tác dụng", lech(goc, co_adapter)[1] > 1e-2, f"{lech(goc, co_adapter)[0]}/{len(so_cau)} câu khác bản gốc")]
    bao = [f"# Train thử {len(mau)} mẫu, lời nhắc {ts.nhac} {digest(nhac)[:8]}", "",
           "Chỉ kiểm tra kỹ thuật. Các câu bên dưới nằm trong tập train nên không cho biết khả năng hiểu câu mới.", "",
           "| Kiểm tra | Đạt | Chi tiết |", "|---|---|---|"]
    bao += [f"| {t} | {'có' if o else 'KHÔNG'} | {c} |" for t, o, c in dat]
    bao += ["", f"Train {giay_train/60:.1f} phút, {giay_train/(len(mau)*epoch):.1f} giây mỗi mẫu. Cả quá trình {(time.perf_counter()-bat_dau)/60:.1f} phút.",
            "", "| Lời nhắc | Mẫu dài nhất và VRAM khi train |", "|---|---|"] + [f"| {t} | {v} |" for t, v in do_vram.items()]
    bang = list(bao)
    bao += ["", "## Trước và sau", ""]
    for d, x, y in zip(so_cau, goc, co_adapter):
        bao += [f"**{d['id']}** `{d['label']}`: {d['input']['cau']}", ""]
        for ten, z in (("Gốc", json.loads(x[0])), ("Sau train", json.loads(y[0])), ("Đáp án", d["target"])):
            bao.append(f"- {ten} `{z['y_dinh']}` | {z['dieu_muon_hoi']} | {z['tra_loi']}")
        bao.append("")
    (ra / "bao_cao.md").write_text("\n".join(bao) + "\n", encoding="utf-8")
    print("\n" + "\n".join(bang), "\n\nĐã ghi:", ra)


if __name__ == "__main__":
    main()
