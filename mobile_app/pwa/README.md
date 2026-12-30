# PWA demo: iPhone ghi âm → laptop STT cục bộ → text về iPhone

Thư mục này chứa giao diện PWA để cài biểu tượng lên Màn hình chính iPhone. API HTTPS và thành phần Whisper cho demo nằm trong `mobile_app/backend`; engine STT dùng chung được đặt tại đó, còn `stt/core.py` chỉ giữ tương thích cho các công cụ STT cũ.

## API mà giao diện gọi

- `GET /health` kiểm tra engine STT đã sẵn sàng; cả health và upload đều yêu cầu Bearer token.
- `POST /v1/stt/transcriptions` gửi `multipart/form-data`, trường file tên `audio`; endpoint từ chối mọi IP ngoài `allowed_clients.txt`.
- JSON phản hồi gồm `request_id`, `status`, `text`, `issues`, `duration_ms`, `processing_ms`, `confirmed`.
- UI và API dùng cùng origin HTTPS, không cần bật CORS.
- Âm thanh chỉ được xử lý trên laptop; API giữ file trong thư mục tạm và xóa sau khi trả lời. Log không chứa nội dung câu nói.
- Token ghép nối được tạo cục bộ tại `.runtime/stt_pwa_tls/pairing_token.txt`; không gửi token qua chat. PWA lưu token riêng trong local storage của iPhone.
- Danh sách IP cho phép nằm tại `.runtime/stt_pwa_tls/allowed_clients.txt`; chỉ điền IP Wi-Fi của iPhone.

## Chuẩn bị HTTPS nội bộ trên laptop

Safari cần HTTPS để trang được phép mở microphone. Script tạo CA cục bộ và chứng chỉ server có SAN khớp IP LAN của laptop. Chỉ cài CA công khai lên iPhone; giữ riêng `local_ca_key.pem` và `server_key.pem` trên laptop.

1. Trên laptop chạy `ipconfig`, tìm IPv4 của adapter Wi-Fi đang dùng.
2. Trong PowerShell tại `D:\graduation_project`, chạy `python mobile_app\backend\pwa_tls.py --ip 192.168.x.x`, thay bằng IPv4 thật. Môi trường Python cần package `cryptography`.
3. Tạo file `.runtime\stt_pwa_tls\allowed_clients.txt` chỉ có một dòng là IPv4 Wi-Fi của iPhone; xem tại iPhone Settings → Wi-Fi → nút (i) của mạng hiện tại → IPv4 Address. API từ chối IP khác và từ chối tất cả nếu file này thiếu/rỗng.
4. Mở PowerShell riêng, chạy `python mobile_app\backend\pwa_ca_download.py`. Nếu Windows hỏi, chỉ cho phép Python truy cập mạng Private; không chọn Public.
5. Trên iPhone cùng Wi-Fi, mở Safari tới `http://IP-LAPTOP:8764/local-ca.mobileconfig`, cài profile vừa tải trong Settings.
6. Vào Settings → General → About → Certificate Trust Settings và bật full trust cho CA demo. iOS yêu cầu bước này với CA cài thủ công. [Hướng dẫn Apple](https://support.apple.com/en-ie/102390).
7. So khớp SHA-256 fingerprint in trên laptop với chứng chỉ cài trên iPhone nếu cần xác minh CA.

`local_ca_key.pem` là khóa riêng CA. Không gửi khóa riêng này cho điện thoại/người khác, không đưa vào kho mã và chỉ dùng chứng chỉ demo trên mạng tin cậy.

## Khởi động API và giao diện PWA

Đọc token trên laptop bằng `Get-Content .runtime\stt_pwa_tls\pairing_token.txt`; chỉ nhập token trực tiếp trong phần Cài đặt kết nối PWA trên iPhone. Không chia sẻ token. Mở PowerShell tại `D:\graduation_project` và bind server riêng vào Wi-Fi IP laptop, một worker:

```powershell
python -m uvicorn mobile_app.backend.pwa_api:app --host 192.168.x.x --port 8443 --workers 1 --ssl-certfile .runtime\stt_pwa_tls\server.crt --ssl-keyfile .runtime\stt_pwa_tls\server_key.pem
```

Cho phép tiến trình Python trên mạng Private nếu Windows hỏi. Trên Safari iPhone mở `https://IP-LAPTOP:8443/`, vào cài đặt PWA nhập mã ghép nối rồi lưu; sau đó chọn Chia sẻ → Thêm vào Màn hình chính. Chỉ sau khi IP iPhone nằm trong allowlist và token đúng, `/health` và upload mới được xử lý.

Nếu IP laptop đổi, tạo lại chứng chỉ với IP mới rồi khởi động server lại. Nếu IP iPhone đổi, cập nhật allowlist. Không mở cổng router ra Internet; dừng API và CA downloader sau buổi demo.

## File và hành vi hiện có

- `index.html`, `styles.css`: giao diện responsive, chữ/nút lớn, trạng thái kết nối và bản chép.
- `app.js`: MediaRecorder, xem trước/thu lại, URL laptop, health check và multipart API client.
- `manifest.webmanifest`: tên, biểu tượng và chế độ standalone.
- `service-worker.js`: cache app shell; bỏ qua API và âm thanh.
- Các PNG biểu tượng nằm trong `icons/`.
- Whisper và backend PWA nằm trong `../backend/`; Whisper tiếp tục dùng cache Hugging Face cũ hoặc `mobile_app/models/huggingface`.
- Adapter Gipformer nằm trong `../backend/gipformer_adapter.py` và là engine mặc định. Whisper small vẫn có thể chọn làm dự phòng bằng `$env:LOCAL_STT_ENGINE = "whisper"` trước khi khởi động API.
- Model Gipformer được tải riêng, ghim revision và xác minh SHA-256 vào `mobile_app/models/gipformer` bằng `python -m mobile_app.backend.prepare_gipformer` từ thư mục gốc. API không tự tải model khi khởi động; file model và runtime local được Git bỏ qua.

Giới hạn demo: Safari chọn MIME type nó hỗ trợ, thường là AAC/MP4; server kiểm tra định dạng thực tế thay vì giả định WAV/16 kHz. Thời lượng giới hạn 0,25–30 giây và dung lượng tối đa 10 MiB. Bản chép là dự thảo cần kiểm tra; PWA không chẩn đoán y tế.
