# Hỗ trợ sức khỏe chủ động cho người cao tuổi bằng mô hình ngôn ngữ nhỏ tại biên

Đồ án ngành Kỹ thuật máy tính, Trường Đại học Công nghệ, ĐHQGHN.

- Sinh viên: Nguyễn Quang Bảo Khánh, MSSV 23020827, lớp K68E-CE1
- Cán bộ hướng dẫn: TS. Nguyễn Kiêm Hùng
- Báo cáo: [bao_cao](bao_cao/)

Hệ thống đo nhịp tim và ước tính SpO₂ bằng ESP32-S3, nhận lời nói tiếng Việt trên điện thoại, rồi dùng Qwen2.5-1.5B-Instruct tinh chỉnh bằng QLoRA để hiểu ý định và trả lời ngắn gọn.

**Đây là nguyên mẫu học tập, không phải thiết bị y tế.** Câu trả lời chưa được nhân viên y tế đánh giá và không thay thế bác sĩ. SpO₂ chỉ là ước tính, chưa hiệu chuẩn.

![Sơ đồ hệ thống](hinh/kientruc.png)

## Kết quả trên 80 câu xác thực

| Tiêu chí | Qwen gốc | Qwen tinh chỉnh, 400 câu | DeepSeek qua API |
|---|---|---|---|
| Đúng ý định | 29/80 | 70/80 | 80/80 |
| Macro-F1 | 0,278 | 0,877 | 1,000 |
| Câu trả lời đúng hướng | 23/80 | 58/80 | 80/80 |
| Trong đó dùng được ngay | 6/80 | 41/80 | 77/80 |
| Nhận ra ca khẩn, chưa có luật hỗ trợ | 3/9 | 8/9 | 9/9 |
| Báo nhầm ca khẩn, chưa có luật hỗ trợ | 2/71 | 5/71 | 0/71 |

Mức đặt trước là 72/80 câu đúng ý định và 85% câu trả lời đúng trọng tâm. Bản tinh chỉnh **chưa đạt** hai mức này. Epoch được chọn trên chính 80 câu xác thực, nên kết quả cần được xác nhận trên câu mới.

## Cấu trúc thư mục

| Thư mục | Nội dung |
|---|---|
| `firmware/esp32/sensor_test` | Chương trình ESP32-S3 đọc MAX30102, MPU6050 và tính nhịp tim |
| `firmware/esp32/analysis` | Script phân tích tín hiệu PPG |
| `mqtt_telemetry` | Cầu nối USB sang MQTT, ước tính SpO₂ |
| `mobile_app` | Máy chủ FastAPI và ứng dụng web trên điện thoại |
| `stt` | Công cụ thử nhận dạng tiếng nói và khử nhiễu |
| `data_pipeline` | Bộ điều khiển hội thoại mà ứng dụng dùng |
| `slm_eval/single` | 80 câu xác thực và cách tính điểm ý định |
| `so_sanh` | Huấn luyện QLoRA, 400 câu huấn luyện, luật hỗ trợ, kết quả đo |
| `so_sanh/web_thu_3_lua_chon` | Chạy ứng dụng với ba lựa chọn mô hình |
| `bao_cao`, `hinh` | Báo cáo và sơ đồ |

Một số file để đối chiếu với báo cáo:

- `so_sanh/train_400_dap_an_da_duyet.jsonl`: 400 câu huấn luyện
- `so_sanh/train_thu/400mau_.../`: cấu hình, mất mát từng bước, kết quả từng epoch. Bản dùng là epoch 3
- `so_sanh/cham_3_lua_chon_80_cau.jsonl`: điểm nội dung từng câu của ba mô hình
- `so_sanh/cau_kho_khan_*.jsonl`: các bộ câu khó về ca khẩn

## Chạy lại

Chạy từ thư mục gốc của repo, trên Windows PowerShell. Các hướng dẫn cũ trong repo ghi `D:\graduation_project`, hãy thay bằng thư mục bạn tải về.

Repo **không chứa** trọng số Qwen, adapter LoRA, mô hình Gipformer và khóa API. Cần chuẩn bị:

1. Tải `Qwen/Qwen2.5-1.5B-Instruct`, revision `989aa7980e4cf806f80c7fef2b1adb7bc71aa306`, vào `models\Qwen2.5-1.5B-Instruct`. Chương trình kiểm mã băm trước khi nạp.
2. Tạo môi trường riêng cho GPU:

```powershell
python -m venv .venv-qlora-merge
.\.venv-qlora-merge\Scripts\python.exe -m pip install -r requirements-qlora.txt
```

### Huấn luyện QLoRA

Cần GPU NVIDIA 4 GB. Trên RTX 2050 mất khoảng 93 phút.

```powershell
.\.venv-qlora-merge\Scripts\python.exe .\so_sanh\train_thu.py . --nhac R4_bo_vi_du --du-lieu .\so_sanh\train_400_dap_an_da_duyet.jsonl --epoch 6 --luu-moi-epoch
```

Kết quả nằm trong một thư mục mới ở `so_sanh\train_thu`. Đo trên 80 câu xác thực:

```powershell
.\.venv-qlora-merge\Scripts\python.exe .\so_sanh\chay_adapter.py . <thư mục vừa tạo> --epoch 3
```

### Ứng dụng

```powershell
python -m pip install -r requirements-ung-dung.txt
python -m mobile_app.backend.prepare_gipformer
```

Sau đó tạo chứng chỉ HTTPS theo [mobile_app/pwa/README.md](mobile_app/pwa/README.md), chép `allowed_clients.example.txt` thành `allowed_clients.txt` với địa chỉ của điện thoại, rồi chạy:

```powershell
python so_sanh\web_thu_3_lua_chon\chay_web.py
```

Muốn dùng DeepSeek thì đặt khóa vào biến môi trường `VILAO_API_KEY`. Không ghi khóa vào file trong repo.

### Firmware

Mở `firmware/esp32/sensor_test/sensor_test.ino` bằng Arduino IDE. Cách nối dây ở [README của firmware](firmware/esp32/sensor_test/README.md).

### Kiểm thử không cần phần cứng

```powershell
python -X utf8 -m unittest mqtt_telemetry.test_bpm mobile_app.backend.test_health_profile mobile_app.backend.test_measurement_readout mobile_app.backend.test_assessment_integration mobile_app.backend.test_spo2_integration
```

## Dữ liệu và vai trò của AI

- Câu hỏi là câu mô phỏng, soạn với sự hỗ trợ của trợ lý AI, không phải lời ghi âm từ người cao tuổi.
- Đáp án huấn luyện do DeepSeek viết nháp, sinh viên soát và duyệt. Phần liên quan y tế được đối chiếu tài liệu, chưa có nhân viên y tế xem.
- Nội dung trả lời của ba mô hình do trợ lý AI Claude chấm giấu tên.
- Tập kiểm tra cuối chưa được mở và không nằm trong repo.

## Nguồn sử dụng lại

- Mô hình nền: Qwen2.5-1.5B-Instruct của Qwen Team
- Phương pháp: LoRA (arXiv:2106.09685), QLoRA (arXiv:2305.14314)
- Nhận dạng tiếng nói: Gipformer 1.5 68M qua Sherpa-ONNX
- Đa thức quy đổi SpO₂: mã tham khảo của Maxim trong thư viện SparkFun MAX3010x
- RNNoise: giấy phép ở `stt/RNNOISE_COPYING.txt`
