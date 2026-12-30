"""Chạy app Lắng nghe, giao diện như cũ. Ô "Mô hình xử lý" có 3 lựa chọn: Qwen gốc, Qwen 400 câu, DeepSeek.

    python so_sanh\\web_thu_3_lua_chon\\chay_web.py            (chạy từ D:\\graduation_project, dừng bằng Ctrl+C)
Không sửa file nào trong mobile_app: phần thêm được ghép vào lúc chạy, app cũ đổi chữ ở chỗ ghép thì báo lỗi ngay.
Laptop mở http://127.0.0.1:8080, iPhone mở địa chỉ https được in ra. Cả hai cần mã ghép nối của app.
IP iPhone được phép: allowed_clients.txt cạnh file này. Khóa DeepSeek đọc từ .runtime, không in và không ghi ra đâu.
"""
import asyncio, hmac, ipaddress, json, os, socket, subprocess, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.request import Request as Goi, urlopen

DAY = Path(__file__).resolve().parent
GOC, TLS = DAY.parents[1], DAY / "tls"
os.chdir(GOC)
sys.path[:0] = [str(GOC), str(DAY.parent)]
os.environ.setdefault("PWA_BPM_DEVICE_ID", "ESP32_PPG_01")      # như README của app

import uvicorn
from fastapi import HTTPException, Response
from starlette.concurrency import run_in_threadpool
import cau_mau_ca_khan, cau_mau_doc_so
from mobile_app.backend import schemas

# App cũ chỉ nhận "qwen" và "deepseek". Giữ "qwen" cho bản 400 câu, thêm "qwen_goc".
MoHinh = Literal["qwen", "qwen_goc", "deepseek"]


class HealthAssessmentRequest(schemas.HealthAssessmentRequest):
    provider: MoHinh | None = None


class HealthAssessmentResponse(schemas.HealthAssessmentResponse):
    provider: MoHinh | None = None


schemas.HealthAssessmentRequest, schemas.HealthAssessmentResponse = HealthAssessmentRequest, HealthAssessmentResponse
from mobile_app.backend import pwa_api as pwa, pwa_tls

CONG_LAN, CONG_MAY, QWEN = 8443, 8080, "http://127.0.0.1:8791"
BAN = {"qwen": "400", "qwen_goc": "goc"}
Y_DINH = {"doc_so_do": "Đọc số đo", "hoi_so_do_binh_thuong": "Hỏi số đo có bình thường không", "hoi_co_nen": "Hỏi có nên làm gì đó", "hoi_cach_xu_tri": "Hỏi cách xử trí", "hoi_nguyen_nhan": "Hỏi nguyên nhân", "hoi_thuoc": "Hỏi về thuốc", "ke_trieu_chung": "Kể triệu chứng", "ngoai_pham_vi": "Ngoài phạm vi"}
pwa.ALLOWED_CLIENTS_PATH = DAY / "allowed_clients.txt"


def doc_khoa():
    """Giải mã khóa ViLao bằng tài khoản Windows đang đăng nhập. Chỉ giữ trong bộ nhớ của chương trình này."""
    lenh = ("[System.Net.NetworkCredential]::new('', (Get-Content -LiteralPath '.runtime\\pwa_vilao_demo.secret' -Raw"
            " | ConvertTo-SecureString)).Password")
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", lenh], cwd=GOC, capture_output=True, text=True, timeout=30)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


# ---- Qwen: thay lượt gọi mô hình cũ, còn lại (xem trước, xác nhận, lưu lịch sử) vẫn là của app
def goi_qwen(d):
    r = Goi(QWEN, data=json.dumps(d).encode(), headers={"Content-Type": "application/json"})
    with urlopen(r, timeout=170) as f:
        return json.load(f)


def so_do(controller, context):
    """Số đo bác đã chọn cho lượt này, theo khuôn {nhip_tim, spo2, gio_do} lúc train."""
    chon = context.confirmed_measurements() if context else {}
    vao = {k: chon[k]["value"] if k in chon else controller.initial_input.get(k) for k in ("heart_rate_bpm", "spo2_percent")}
    tron = lambda x: int(x) if x is not None and x == int(x) else x      # 74 chứ không phải 74.0
    gio = next((m["measured_time"][:5] for m in chon.values() if m.get("measured_time")), None)
    return dict(nhip_tim=tron(vao["heart_rate_bpm"]), spo2=tron(vao["spo2_percent"]), gio_do=gio)


def dien(t, so):
    try:
        return cau_mau_doc_so.dien_so(t, so)
    except ValueError:
        return t + "  [mô hình dùng số đang thiếu]"


chay_cu, dong_goi_cu, ho_so_cu, quyen_cu = pwa.run_assessment, pwa.assessment_response, pwa.profile_context, pwa.authorize_lan_client


async def run_assessment(controller, simulated=False, provider="qwen", *, bpm_context=None, **k):
    if provider == "deepseek":
        return await chay_cu(controller, simulated, provider, bpm_context=bpm_context, **k)
    t0, cau, so = time.perf_counter(), controller.initial_input["speech_text"].strip(), so_do(controller, bpm_context)
    try:
        d = await run_in_threadpool(goi_qwen, {"ban": BAN[provider], "cau": cau, "so_do": so})
    except HTTPError:
        raise HTTPException(500, "Qwen gặp lỗi ở câu này. Bác có thể gửi lại.")
    except (URLError, OSError):
        raise HTTPException(503, "Qwen đang nạp trên laptop. Bác chờ khoảng một phút rồi gửi lại.")
    kq = {x: d[x] for x in ("y_dinh", "dieu_muon_hoi", "tra_loi")}
    khan = cau_mau_ca_khan.ap_dung(cau, kq)
    het = cau_mau_doc_so.ap_dung(cau, so, khan)
    ghi = [n for n, x in (("Lời dặn cấp cứu do chương trình soạn sẵn.", khan["tra_loi"] != kq["tra_loi"]),
                          ("Câu đọc số do chương trình viết.", het["tra_loi"] != khan["tra_loi"]),
                          ("Câu trả lời bị cắt vì quá dài.", d["bi_cat"])) if x]
    controller.closed = True
    return dict(response_source="model", inference_backend="qwen-nf4:" + BAN[provider], raw_model_output=json.dumps(kq, ensure_ascii=False),
                action="emergency_now" if khan["tra_loi"] != kq["tra_loi"] else None, ghi_chu=" ".join(ghi), closed=True,
                delivered_output=dict(intent="request_guidance", emotion="unclear", risk_level=None, follow_up_question=None,
                                      risk_reason=f"Qwen hiểu là: {Y_DINH.get(kq['y_dinh'], kq['y_dinh'])}. {kq['dieu_muon_hoi']}",
                                      recommendation=dien(het["tra_loi"], so))), round((time.perf_counter() - t0) * 1000)


def assessment_response(session_id, controller, decision, *a, **k):
    r = dong_goi_cu(session_id, controller, decision, *a, **k)
    r.disclaimer = " ".join(x for x in (decision.get("ghi_chu"), r.disclaimer) if x)
    return r


def profile_context(*a, external=False, **k):
    """Hai bản Qwen chỉ nhận lời nói và số đo, nên không hiện hồ sơ như thể đã dùng."""
    return ho_so_cu(*a, external=external, **k) if external else {}


def authorize_lan_client(request, authorization):
    """Trình duyệt trên chính laptop khỏi cần nằm trong danh sách IP, vẫn phải có mã ghép nối."""
    if request.client.host != "127.0.0.1" or request.scope["server"][1] != CONG_MAY:
        return quyen_cu(request, authorization)
    if request.headers.get("host") not in (f"127.0.0.1:{CONG_MAY}", f"localhost:{CONG_MAY}"):
        raise HTTPException(403, "Địa chỉ mở app không đúng.")
    ma = request.app.state.pairing_token
    if not ma or not authorization or not hmac.compare_digest(authorization.encode(), ("Bearer " + ma).encode()):
        raise HTTPException(401, "Mã ghép nối không đúng hoặc chưa được nhập.")


for f in (run_assessment, assessment_response, profile_context, authorize_lan_client):
    setattr(pwa, f.__name__, f)

# ---- Giao diện cũ, chỉ đổi danh sách trong ô "Mô hình xử lý" và chỗ ghi tên mô hình
GHEP = {
    "index.html": [('<option value="deepseek" disabled>DeepSeek V4.1 Flash qua ViLao</option><option value="qwen" selected>Qwen cục bộ</option>',
                    '<option value="qwen_goc">Qwen gốc</option><option value="qwen" selected>Qwen đã train 400 câu</option>'
                    '<option value="deepseek" disabled>DeepSeek V4.1 Flash qua ViLao</option>')],
    "app.js": [
        ('ui.modelSelect.value = enabled ? (preferredProvider || "deepseek") : "qwen";',
         'ui.modelSelect.value = preferredProvider && (preferredProvider !== "deepseek" || enabled) ? preferredProvider : "qwen";'),
        ('session.provider === "qwen" ? "Qwen" : ""', 'session.provider === "qwen" ? "Qwen" : session.provider === "qwen_goc" ? "Qwen gốc" : ""'),
        ('isReadout ? "SỐ ĐO PHIÊN NÀY" : result.risk_level',
         'isReadout ? "SỐ ĐO PHIÊN NÀY" : payload.inference_backend?.startsWith("qwen-nf4:")\n'
         '      ? (payload.action === "emergency_now" ? "CẦN GỌI CẤP CỨU NGAY" : "") : result.risk_level'),
        ('"Kết quả từ Qwen."', '(payload.provider === "qwen_goc" ? "Kết quả từ Qwen gốc." : "Kết quả từ Qwen đã train 400 câu.")'),
    ],
}


def ghep(ten):
    t = (pwa.PWA_DIR / ten).read_text(encoding="utf-8")
    for cu, moi in GHEP[ten]:
        if t.count(cu) != 1:
            raise SystemExit(f"{ten} của app đã đổi, không ghép được đoạn: {cu[:60]}")
        t = t.replace(cu, moi)
    return t


TRANG, MA_JS = ghep("index.html"), ghep("app.js")
app = pwa.app
tinh = app.router.routes.pop()          # thư mục giao diện phải đứng cuối


@app.get("/")
@app.get("/index.html")
async def trang():
    return Response(TRANG, media_type="text/html", headers={"Cache-Control": "no-cache"})


@app.get("/app.js")
async def ma_js():
    return Response(MA_JS, media_type="text/javascript", headers={"Cache-Control": "no-cache"})


app.router.routes.append(tinh)


def ip_wifi():
    if "--ip" in sys.argv:
        return sys.argv[sys.argv.index("--ip") + 1]
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))        # UDP, không gửi gói nào, chỉ hỏi Windows sẽ dùng IP nào
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def chung_chi(ip):
    """Tạo chứng chỉ https cho IP hiện tại, ký bằng CA demo mà iPhone đã cài. Không đụng chứng chỉ cũ."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    crt, key = TLS / f"{ip}.crt", TLS / f"{ip}.key.pem"
    if crt.exists() and key.exists():
        return crt, key
    ca_key = serialization.load_pem_private_key((pwa_tls.OUTPUT / "local_ca_key.pem").read_bytes(), password=None)
    ca = x509.load_pem_x509_certificate((pwa_tls.OUTPUT / "local_ca.crt").read_bytes())
    k, now, dc = rsa.generate_private_key(public_exponent=65537, key_size=2048), datetime.now(timezone.utc).replace(tzinfo=None), ipaddress.ip_address(ip)
    c = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ip)])).issuer_name(ca.subject)
         .public_key(k.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=397))
         .add_extension(x509.SubjectAlternativeName([x509.IPAddress(dc)]), critical=False)
         .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
         .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
         .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
         .sign(ca_key, hashes.SHA256()))
    TLS.mkdir(exist_ok=True)
    pwa_tls.write_key(key, k)
    crt.write_bytes(c.public_bytes(serialization.Encoding.PEM))
    return crt, key


async def main():
    ip = ip_wifi()
    a = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=CONG_MAY, log_level="warning"))
    viec = [asyncio.create_task(a.serve())]
    may = [a]
    while not a.started and not viec[0].done():      # chờ nạp xong phần chép lời rồi mới mở cho iPhone
        await asyncio.sleep(.2)
    print(f"Laptop:  http://127.0.0.1:{CONG_MAY}", flush=True)
    if ip:
        crt, key = chung_chi(ip)
        b = uvicorn.Server(uvicorn.Config(app, host=ip, port=CONG_LAN, log_level="warning", lifespan="off", ssl_certfile=str(crt), ssl_keyfile=str(key)))
        may.append(b)
        viec.append(asyncio.create_task(b.serve()))
    print(f"iPhone:  https://{ip}:{CONG_LAN}" if ip else "iPhone:  laptop chưa nối Wi-Fi", flush=True)
    print("DeepSeek:", "đã có khóa" if os.environ.get("VILAO_API_KEY") else "chưa đọc được khóa, lựa chọn này sẽ tắt", flush=True)
    await asyncio.wait(viec, return_when=asyncio.FIRST_COMPLETED)
    for m in may:
        m.should_exit = True
    await asyncio.gather(*viec, return_exceptions=True)


if __name__ == "__main__":
    kin = {k: v for k, v in os.environ.items() if k != "VILAO_API_KEY"}
    qwen = subprocess.Popen([str(GOC / ".venv-qlora-merge/Scripts/python.exe"), "-u", str(DAY / "may_chu_qwen.py")],
                            cwd=GOC, env={**kin, "PYTHONIOENCODING": "utf-8", "HF_HUB_OFFLINE": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    try:
        os.environ.update(VILAO_API_KEY=os.environ.get("VILAO_API_KEY") or doc_khoa(), PWA_DEEPSEEK_REAL_ALLOWED="1")
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    finally:
        qwen.terminate()
