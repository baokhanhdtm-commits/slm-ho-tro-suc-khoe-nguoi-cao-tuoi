# Kiểm thử MAX30102 và MPU6050 trên ESP32-S3

Sketch đọc dữ liệu thô qua I²C và gửi CSV qua Serial. MAX30102 lấy Red/IR từ FIFO, MPU6050 lấy gia tốc và con quay ba trục. Mỗi cảm biến được cấu hình 100 Hz và có trạng thái riêng. Mã dùng thư viện `Wire` đi kèm gói board ESP32.

## Mở sketch và chọn cổng

1. Mở `D:\graduation_project\firmware\esp32\sensor_test\sensor_test.ino` trong Arduino IDE.
2. Chọn **Tools → Board → esp32 → ESP32S3 Dev Module** cho board S3 phổ thông. Chọn đúng tên board nếu đã có mục riêng.
3. Cắm board bằng cáp USB truyền dữ liệu và chọn cổng ở **Tools → Port**.

| Cổng USB đang cắm | Cấu hình trong Tools |
| --- | --- |
| Cổng USB native của ESP32-S3 | **USB Mode → Hardware CDC and JTAG**, **USB CDC On Boot → Enabled** |
| Cổng qua chip USB–UART của board | **USB CDC On Boot → Disabled** để `Serial` xuất qua UART0 |

Bấm **Verify**, sau đó **Upload**. Mở **Serial Monitor** ở **460800 baud**. Dòng `STATE` lặp mỗi giây nên vẫn xem được trạng thái nếu mở monitor sau khi khởi động.

## Nối dây

Sơ đồ sau dùng chân mặc định của **ESP32S3 Dev Module** trong Arduino-ESP32 4.0.0. Sketch lấy chân từ `SDA` và `SCL` của board đang chọn.

| Board ESP32-S3 | MAX30102 breakout | MPU6050 breakout |
| --- | --- | --- |
| GPIO8 (SDA) | SDA | SDA |
| GPIO9 (SCL) | SCL | SCL |
| GND | GND | GND |

Tắt nguồn trước khi nối dây. Cấp nguồn theo thông số của từng breakout. Giữ mức logic và pull-up SDA/SCL ở 3,3 V. Với MPU6050, nối AD0 về GND để chọn địa chỉ `0x68` nếu module chưa đặt mức sẵn. Firmware kiểm tra cả `0x68` và `0x69`. Các chân INT có thể để hở. Bus I²C chạy 100 kHz ở bản kiểm thử này.

## Xem kết quả

Thử riêng MPU6050, riêng MAX30102, rồi chạy cả hai trên cùng bus.

- Khi khởi động, chế độ `view` hiện tối đa hai dòng mẫu mỗi giây cho mỗi cảm biến. MPU6050 hiển thị gia tốc bằng g, độ lớn gia tốc `|a|` và vận tốc góc bằng °/s. MAX30102 hiển thị số đếm Red/IR. Các dòng `STATE` vẫn xuất hiện để kiểm tra kết nối và bộ đếm lỗi.
- Trong Serial Monitor, chọn **New Line**, gõ `raw` rồi nhấn Enter để nhận CSV đầy đủ cho việc lưu log. Gõ `view` để trở về tốc độ hiển thị chậm. Cả hai chế độ đều lấy mẫu theo cấu hình 100 Hz.
- Với MPU6050, xác nhận `imu_state=1`, `imu_id=104` và `imu_valid=1`. Giữ yên rồi xoay module để xem sáu trục thay đổi. Chia giá trị gia tốc cho 4096 để ra g, chia giá trị con quay cho 32,8 để ra °/s.
- Với MAX30102, xác nhận `ppg_state=1`, `ppg_id=21` và `ppg_valid=1`. Đặt rồi nhấc ngón tay để kiểm tra tín hiệu Red/IR.
- Khi chạy chung, kiểm tra cả hai trạng thái bằng `1`, đếm mẫu hợp lệ của từng cảm biến theo thời gian và theo dõi `ppg_overflows`, `late_polls` và `uart_errors`. Với chỉ một module nối dây, trạng thái `2` của module vắng mặt là kết quả dự kiến.

```text
RAW,seq,record_ms,ppg_state,ppg_valid,ppg_ms,red,ir,imu_state,imu_valid,imu_ms,ax,ay,az,gx,gy,gz
STATE,t_ms,ppg_state,ppg_id,imu_state,imu_addr,imu_id,ppg_overflows,late_polls,uart_errors
```

Trạng thái `0` nghĩa là đang đợi dò, `1` là sẵn sàng, `2` là lỗi đọc hoặc cấu hình và `3` là sai mã thiết bị. Khi một cảm biến mất phản hồi, sketch tiếp tục đọc cảm biến còn lại nếu bus vẫn hoạt động và thử kết nối lại sau khoảng 1 giây.

Dấu thời gian là mili giây kể từ lúc khởi động. `ppg_ms` được ước tính theo thời điểm đọc FIFO và chu kỳ 10 ms. Chỉ dùng cột dữ liệu của cảm biến có cờ `*_valid=1`. `uart_errors` đếm các dòng bỏ qua hoặc gửi thiếu, có thể tăng trước khi máy tính mở cổng USB native.

### Đọc lại cấu hình MAX30102

Khi `ppg_state=1`, chọn **New Line** trong Serial Monitor, gửi `regs` và lưu dòng `PPG_REGS` cùng log. Giá trị kỳ vọng theo cấu hình hiện tại là `PART_ID=0x15`, `FIFO_CONFIG=0x00`, `MODE_CONFIG=0x03`, `SPO2_CONFIG=0x27`, `LED1_PA=0x24` và `LED2_PA=0x24`. Dòng `ERROR,ppg_config_read` báo đọc I²C không thành công. Lệnh chỉ đọc thanh ghi cấu hình, không lấy mẫu khỏi FIFO.

### Thử dòng LED

Gửi `led1`, `led2`, `led3` hoặc `led4` trong chế độ `view` hoặc `raw`. Hai thanh ghi `LED1_PA` và `LED2_PA` được ghi cùng giá trị tương ứng `0x18`, `0x24`, `0x30` hoặc `0x40`. Board gửi `PPG_LED_CHANGE,t_ms,0xNN` sau khi xác nhận cả hai thanh ghi, rồi gửi `PPG_REGS`. Dữ liệu FIFO còn chờ có thể chứa mẫu từ trước mốc đổi. Đọc theo từng pha và bỏ đoạn đầu mỗi pha của thí nghiệm F. Khi thấy `ERROR,ppg_led_config`, chạy lại `regs` sau khi cảm biến tự kết nối lại. Board dùng lại mức LED đã xác nhận khi cảm biến tự kết nối lại và về `0x24` khi khởi động lại ESP32.

Script `firmware/esp32/analysis/capture_ppg_trial.ps1` nhận mã như `D2-1`, tự gửi lệnh LED và đối chiếu bản đọc lại đầy đủ trước khi chọn `raw`. `SPO2_CONFIG=0x27`, `FIFO_CONFIG=0x00` và `MODE_CONFIG=0x03` là các giá trị cố định cho thí nghiệm.

Truyền `-FingerOffConfirmed` sau khi xác nhận ngón đang rời mặt LED. Chờ dòng `PLACE_FINGER` trước khi đặt. Dòng `CONTACT_STATE` ghi bốn trạng thái quang học để chẩn đoán, còn mốc `contact_start_ms` được xác định từ ngưỡng phát hiện ngón. Mã `E1`–`E3` chọn D3 trong 120 giây. Mã `F1`–`F3` giữ `raw` liên tục và đổi LED theo ba pha, mỗi pha 45 giây với thanh ghi xác nhận sau mỗi lần đổi.

```text
PPG_DIAG,t_ms,status1_or,alc_observations,pwr_observations,ppg_i2c_errors,imu_i2c_errors,fifo_wr,fifo_rd,fifo_ovf,pending_max,int_enable1
```

Firmware đọc Interrupt Status 1 và các con trỏ FIFO trong một lần đọc liên tiếp từ `0x00` đến `0x06`, trước khi đọc dữ liệu FIFO. ALC_OVF được bật ở `INT_ENABLE1=0x20`. PWR_RDY đọc được cả khi khởi tạo và khi cảm biến cấp nguồn lại trong lúc chạy. Số đếm là số lần đọc thấy cờ, do mỗi cờ giữ trạng thái đến khi được đọc/xóa. `status1_or` và `pending_max` tích lũy đến khi gửi được dòng chẩn đoán. Cấu trúc `RAW` và `STATE` giữ nguyên. `fifo_ovf` là giá trị ở lần đọc FIFO gần nhất, còn số lần tràn tích lũy nằm trong `STATE`. [Datasheet MAX30102](https://www.analog.com/media/en/technical-documentation/data-sheets/max30102.pdf)

### Tính BPM và đối chiếu Red–IR từ log

Chạy lệnh sau trong thư mục gốc của dự án. Log cần có dữ liệu `RAW` cùng mốc `# contact_start_ms=` (hoặc `# contact_detected_ms=`). Mốc kết thúc lấy từ `# finger_release_ms=` khi quan sát được lúc nhấc ngón hoặc `# capture_end_ms=` khi dừng thu theo thời gian.

```powershell
python -B firmware/esp32/analysis/ppg_quality_check.py outputs/sensor_tests/esp32_ppg_reference_repeat_20261205_113339_123.log
```

- `bpm` lấy từ trung vị khoảng cách giữa các đỉnh IR sau khi cửa sổ tiếp xúc 30 giây đạt kiểm tra chất lượng. Khi IR bị loại, `bpm` là `null` và `reasons` ghi lý do.
- `red_cross_check` đếm số đỉnh ở mỗi kênh và số cặp đỉnh trùng thời điểm trong dung sai 150 ms. Kết quả đối chiếu đi kèm BPM dưới dạng thông tin chẩn đoán.
- `--baseline` và `--prominence` dùng khi cần chạy lại các phép so sánh BPM theo đỉnh phổ trước đó.
- `--negative` dùng V0-Negative. IR đã lọc chỉ được đảo dấu tại đầu vào bộ chọn đỉnh hai ngưỡng. Trường `bpm` vẫn lấy theo khoảng đỉnh và dùng chung tiêu chí chất lượng với V0. Red giữ nguyên cực tính trong trường đối chiếu nên số đỉnh trùng lúc này mang tính mô tả.
