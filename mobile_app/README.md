# Mobile demo

Mã phục vụ demo iPhone được gom tại đây để dễ tìm và chỉnh sửa.

- `pwa/`: giao diện PWA, thu âm và hiển thị bản chép.
- `backend/`: API HTTPS, service, engine Gipformer qua Sherpa-ONNX và bộ dự phòng Whisper chạy cục bộ trên laptop.
- `models/`: vị trí cache model riêng của project; file model bị Git bỏ qua.
- `../.runtime/stt_pwa_tls/`: chứng chỉ, khóa riêng, token ghép nối và allowlist. Đây là dữ liệu runtime riêng tư, không đưa vào kho mã.

## Lệnh chạy trên laptop

Chạy từ `D:\graduation_project` trong PowerShell. Thay địa chỉ mẫu bằng IPv4 Wi-Fi hiện tại của laptop.

```powershell
python mobile_app\backend\pwa_tls.py --ip 192.168.x.x
python mobile_app\backend\pwa_ca_download.py
python -m uvicorn mobile_app.backend.pwa_api:app --host 192.168.x.x --port 8443 --workers 1 --ssl-certfile .runtime\stt_pwa_tls\server.crt --ssl-keyfile .runtime\stt_pwa_tls\server_key.pem
```

Hai lệnh đầu chỉ cần chạy theo hướng dẫn cài HTTPS trong [PWA README](pwa/README.md). API cần chạy trong cửa sổ PowerShell riêng khi demo.

Các công cụ pilot STT và khử nhiễu không thuộc giao diện mobile, nên vẫn ở `stt/`; `stt/core.py` chuyển tiếp sang engine trong `backend/` để giữ tương thích.

## Engine STT đang dùng

Gipformer 1.5 68M qua Sherpa-ONNX CPU là engine mặc định của PWA. Runtime Sherpa-ONNX và model đã được chuẩn bị trên máy này. Trên máy cài mới, các lệnh dưới đây cài runtime tối thiểu và tải đúng bốn artifact STT đã ghim revision/hash:

```powershell
python -m pip install --only-binary=:all: sherpa-onnx==2.0.1
python -m mobile_app.backend.prepare_gipformer
```

Lệnh tải model cần mạng và chỉ tải artifact công khai đã liệt kê; API chạy sau đó không kết nối Hugging Face. Các file nằm trong `mobile_app/models/gipformer/` và bị Git bỏ qua. Khởi động API thông thường sẽ dùng Gipformer. Để chọn Whisper small làm engine dự phòng cho một phiên PowerShell:

```powershell
$env:LOCAL_STT_ENGINE = "whisper"
```

Để trở lại mặc định Gipformer trong cùng cửa sổ, xóa biến môi trường rồi khởi động lại API:

```powershell
Remove-Item Env:LOCAL_STT_ENGINE
```

## Ghi âm, hồ sơ và nhận định

- PWA nhận bản chép từ Gipformer trên laptop. Người dùng có thể sửa lỗi nghe nhầm, rồi xác nhận trước khi gửi sang bước nhận định.
- Chạm avatar để lưu thông tin tự khai, chọn các nhóm thông tin được phép sử dụng và xem tối đa 20 phiên mới nhất. Quyền sử dụng từng nhóm mặc định tắt. Hồ sơ lưu trên laptop và được tải qua API đã ghép nối.
- Ô nhập thủ công tuổi, hoàn cảnh, nhịp tim và SpO₂ đã được chuyển khỏi biểu mẫu nhận định. Tuổi lấy từ hồ sơ khi được phép. Hai mô hình phân tích hoàn cảnh dựa trên bản chép và các lượt làm rõ. SpO₂ nhận từ cầu nối khi bật chế độ ước tính thử nghiệm.
- Backend tiếp tục dùng schema năm trường đầu vào và JSON sáu trường đầu ra. Các mục hồ sơ liên quan được thêm dưới dạng dữ kiện tự khai. Nếu chỉ yêu cầu đọc số đo, backend trả trực tiếp từ số của phiên với response_source là session_measurements.
- Hồ sơ lưu trong bảng personal_profile. Khi FastAPI khởi động, migration chỉ tạo bảng và bổ sung profile_snapshot_json vào health_sessions nếu thiếu. Cột mới để trống trên những phiên cũ. Snapshot được lưu cùng kết quả và không bị sửa khi cập nhật hồ sơ.
- API đọc/sửa hồ sơ và đọc lịch sử là GET/PUT /v1/health/profile và GET /v1/health/history. Hai bước xem trước của nhận định và câu trả lời làm rõ dùng cùng xác thực LAN và Cache-Control: no-store. Bản xem trước xác định chính xác hồ sơ và số đo được dùng. Nếu dữ kiện thay đổi trước lúc gửi, app yêu cầu xem lại và xác nhận lại.
- API dữ liệu nhập tay và mô phỏng vẫn phục vụ kiểm thử. Chạy PWA thường với PWA_SENSOR_DEMO=0. File SQLite nằm ở .runtime/health_history.sqlite3 và chỉ dùng cục bộ.

## Chọn mô hình trong luồng thu âm

- Chọn **Qwen cục bộ** hoặc **DeepSeek V4.1 Flash qua ViLao**, thu âm, sửa và xác nhận bản chép, rồi bấm **Gửi nhận định**. Các lượt bổ sung dùng model đã chọn khi mở phiên.
- Cấu hình `VILAO_API_KEY` trong môi trường của Uvicorn để bật DeepSeek. Trên laptop đã lưu khóa bằng Windows DPAPI, có thể nạp từ cùng tài khoản Windows trước khi chạy lệnh Uvicorn ở trên.

```powershell
$env:PWA_DEEPSEEK_REAL_ALLOWED = '1'
$env:VILAO_API_KEY = [System.Net.NetworkCredential]::new('', (Get-Content -LiteralPath '.runtime\pwa_vilao_demo.secret' -Raw | ConvertTo-SecureString)).Password
```

- PWA ưu tiên DeepSeek khi PWA_DEEPSEEK_REAL_ALLOWED=1 và tiến trình FastAPI đã nhận VILAO_API_KEY. Chọn Qwen để xử lý cục bộ. Trước mỗi lượt DeepSeek, xem nội dung gửi qua ViLao, bỏ các mục hồ sơ hoặc số đo không muốn gửi và xác nhận. Tên hiển thị trong hồ sơ dùng ở giao diện.

## Hiển thị BPM từ ESP32-S3 qua USB và MQTT

Chạy các lệnh từ `D:\graduation_project`. Cắm ESP32-S3 qua USB và đóng Serial Monitor để cầu nối mở COM9. Dùng bản firmware đã kiểm thử, với Adaptive 10–30 giây làm chế độ mặc định của cầu nối. Thêm `--mode bpm30` để chạy baseline.

1. Cài phụ thuộc trên laptop nếu thiếu.

   ```powershell
   python -m pip install pyserial==3.5 'paho-mqtt>=2,<3'
   ```

2. Mở cửa sổ Mosquitto. Dùng listener nội bộ ở `127.0.0.1:1883`. Nếu đã có broker nội bộ trên cổng đó, dùng tiến trình hiện có.

   ```powershell
   & 'D:\Mosquitto\mosquitto.exe' -c '.\mqtt_telemetry\bpm-local.conf'
   ```

3. Mở cửa sổ cầu nối. Thay `COM9` nếu Windows gán cổng khác. Cầu nối tự gửi `bpmad` khi MAX30102 sẵn sàng và thử lại sau khi USB kết nối lại.

   ```powershell
   python -m mqtt_telemetry.bpm_usb_bridge --port COM9 --device-id ESP32_PPG_01
   ```

4. Mở cửa sổ FastAPI. Dùng IP Wi-Fi hiện tại đã cấp chứng chỉ và mã ghép nối của PWA. Tên thiết bị phải khớp tên đã truyền cho cầu nối.

   ```powershell
   $env:PWA_BPM_DEVICE_ID = 'ESP32_PPG_01'
   $pwaLanIp = '192.168.x.x'
   python -m uvicorn mobile_app.backend.pwa_api:app --host $pwaLanIp --port 8443 --workers 1 --ssl-certfile .runtime\stt_pwa_tls\server.crt --ssl-keyfile .runtime\stt_pwa_tls\server_key.pem
   ```

5. Tải lại PWA trên iPhone. Hai thẻ **Nhịp tim (HR)** và **SpO₂** luôn hiện. Nếu chưa ghép nối, bấm **Kiểm tra** để mở phần nhập mã. Trạng thái chưa đặt ngón, đang cập nhật, tín hiệu chưa đủ chất lượng hoặc mất kết nối đều hiển thị `--`. Khi số dùng được, thẻ hiển thị BPM và tuổi số đo. Thẻ SpO₂ hiển thị ước tính khi chất lượng đạt và thời hạn còn hiệu lực.

Topic BPM là `medical/telemetry/bpm/ESP32_PPG_01`, QoS 1 và không retain. Các mốc `measured_at` và `valid_until` dùng Unix mili giây. FastAPI kiểm tra hạn trên mỗi lượt đọc và trả `remaining_ms` để PWA tự xóa BPM giữa các lần polling. Endpoint `GET /v1/health/measurements/current` dùng xác thực LAN hiện có và `Cache-Control: no-store`.

Để chẩn đoán RAW, thêm `--raw --uart-log .runtime\ppg_usb_diagnostic.log` vào lệnh cầu nối với tên file mới. Log chỉ lưu cục bộ. Cầu nối chỉ phát bản tin trạng thái/BPM lên MQTT.

### Kiểm thử BPM

```powershell
python -X utf8 -B -m unittest mqtt_telemetry.test_bpm -v
$env:PPG_TEST_MOSQUITTO = 'D:\Mosquitto\mosquitto.exe'
$env:PPG_TEST_BROWSER = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
python -X utf8 -B -m unittest mqtt_telemetry.test_bpm_integration -v
```

Kiểm thử trình duyệt dùng Playwright Python, Edge headless và Mosquitto loopback trên cổng tạm. Có thể đặt `PPG_TEST_SERIAL=COM9` để kiểm tra thêm xác nhận `bpmad` từ board và truyền trạng thái qua USB. Kiểm tra này dùng trạng thái khởi tạo, không cần đặt ngón hay ghi RAW.

Bản firmware chẩn đoán tùy chọn được build riêng với `--build-property 'compiler.cpp.extra_flags=-DPPG_BRIDGE_DIAGNOSTICS'`. Bản này phát `UPDATING`, `PPG_I2C_ERROR` và `PPG_I2C_READY`, đồng thời báo gián đoạn rõ khi FIFO tràn. Cầu nối hỗ trợ cả bản đã kiểm thử và bản chẩn đoán.

## Bật SpO₂ ước tính trên app

Cầu nối USB có tùy chọn SpO₂. Dùng một tiến trình bridge cho COM của ESP32, ví dụ:

~~~powershell
python -m mqtt_telemetry.bpm_usb_bridge --port COM9 --device-id ESP32_PPG_01 --spo2
~~~

Cần numpy và scipy trên laptop. Bridge dùng lệnh RAW sẵn có để đọc Red–IR song song với BPM đã tính trên board. Bridge chỉ tính SpO₂ khi đọc được cấu hình D3, 100 Hz, ADC 4096 nA và FIFO averaging 1. Phân tích cửa sổ 20 giây đã thu xong, kiểm tra tiếp xúc, tính liên tục, clipping, đồng thuận Red–IR và độ phân tán tỷ số. Sau đó ước tính theo phép đổi của thuật toán tham chiếu MAXREFDES117. Vì cách ước lượng AC/DC và module của đồ án chưa được hiệu chuẩn cùng thiết bị tham chiếu, giá trị được gắn nhãn thử nghiệm.

Sensor → USB → topic medical/telemetry/spo2/ESP32_PPG_01 → FastAPI → PWA. SpO₂ có trạng thái và hạn riêng. Mẫu lỗi, hết hạn hoặc mất tiếp xúc hiển thị -- trên app. Trước nhận định, kiểm tra mục Thông tin sử dụng và chọn dùng số đo của mình. Có thể bỏ riêng SpO₂. Bản chụp số đã chọn được lưu khi dùng nhận định hoặc yêu cầu đọc số, và tuân theo xác nhận ViLao hiện có.

[Thiết kế MAXREFDES117 của Analog Devices](https://www.analog.com/en/resources/reference-designs/maxrefdes117.html) · [Quan hệ R trong mã tham chiếu SparkFun/Maxim](https://github.com/sparkfun/SparkFun_MAX3010x_Sensor_Library/blob/master/src/spo2_algorithm.h)

## Nhận định và đọc lại số đo MAX30102

1. Chạy broker, cầu nối và FastAPI như phần trên. Trong cửa sổ FastAPI, đặt `$env:PWA_SENSOR_DEMO = '0'` cho phiên dùng cảm biến thật. Tải lại PWA để nhận giao diện mới.
2. Đo BPM của chính mình, xem số hợp lệ trên thẻ MAX30102, ghi âm rồi gửi bản ghi. Có thể nhấc ngón trước khi ghi. Backend gắn lần tiếp xúc gần nhất của thiết bị đã cấu hình vào bản ghi khi nhận upload.
3. Kiểm tra bản chép, xem mục **Thông tin sử dụng**, tick xác nhận số đo là của mình nếu muốn đưa vào lượt hiện tại, chọn mô hình và xác nhận gửi. Ví dụ **Đọc BPM vừa đo** dùng số hợp lệ gần nhất trong vòng hai phút của đúng lần tiếp xúc. **Đọc nhịp tim hiện tại** chỉ dùng số còn hạn của lần đó. Hai yêu cầu đọc đơn thuần này xử lý ngay tại laptop. Câu hỏi cần giải thích hoặc có lời kể triệu chứng đi qua mô hình đã chọn.
4. Kiểm tra nguồn và giờ đo dưới kết quả. Khi hỏi tiếp, backend kiểm tra lại BPM còn hạn của lần tiếp xúc đã gắn. Nếu đặt ngón lại thành lần khác, tạo bản ghi mới để xác nhận chủ thể. Câu hỏi về số đã dùng trong phiên có thể lấy snapshot của phiên đang hỏi đáp. Trên cùng trang, PWA có thể tham chiếu phiên MAX30102 trước đó trong 30 phút từ cùng iPhone. Lịch sử SQLite vẫn giữ snapshot gốc.

Sau khi có chấp thuận triển khai cho dịch vụ xử lý dữ liệu sức khỏe thật, đặt `$env:PWA_DEEPSEEK_REAL_ALLOWED = '1'` trong cửa sổ chạy FastAPI, nạp khóa ViLao và khởi động lại. DeepSeek trở thành mặc định khi khả dụng. Bác vẫn có thể chọn Qwen. Với lượt DeepSeek thật, bỏ thông tin định danh khỏi bản chép và tick xác nhận gửi riêng ở mỗi lượt. Backend gửi bản chép được xác nhận, số đo và các lượt làm rõ cần thiết. Định danh thiết bị, timestamp, dữ liệu RAW và lịch sử SQLite giữ ở laptop. Bộ che định danh chỉ nhận dạng một số mẫu phổ biến như email và số điện thoại, nên vẫn cần rà bản chép.

Các lần gọi mô hình lưu tên lựa chọn, backend thực tế, độ trễ, snapshot và kết quả kiểm tra đầu ra. `comparison_key` trong kết quả điều phối dùng để ghép các lượt thử trên cùng đầu vào và snapshot đã duyệt. Có thể dùng kết quả đó để chấm độ chính xác khi đọc số, thời điểm, chủ thể, phủ định, giữ dữ kiện nhiều lượt, số liệu bịa, chất lượng tiếng Việt, độ trễ và an toàn. Chấm theo câu hỏi và dữ liệu tham chiếu đã kiểm chứng.

```powershell
python -X utf8 -B -m unittest mobile_app.backend.test_assessment_integration mobile_app.backend.test_measurement_readout data_pipeline.test_dialogue_controller data_pipeline.policy.test_contract mqtt_telemetry.test_bpm
```

Kiểm thử nhận định dùng transcript và BPM tổng hợp, hai mô hình giả lập và SQLite tạm. Bước đo trực tiếp vẫn là thử nghiệm chức năng. Khoảng khóa 0,50 giây có thể bỏ sót nhịp trên 120 BPM. Độ chính xác BPM cần các cặp tham chiếu đồng bộ.
