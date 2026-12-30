"""
=============================================================================
ĐỒ ÁN NGÀNH KỸ THUẬT MÁY TÍNH - K68E-CE1
Hệ thống chẩn đoán sức khỏe chủ động cho người cao tuổi sử dụng SLM tại biên
Sinh viên thực hiện: Nguyễn Quang Bảo Khánh | MSSV: 23020827
Cán bộ hướng dẫn: TS. Nguyễn Kiêm Hùng

Module: Cấu hình MQTT Broker và Chuẩn dữ liệu Telemetry Y tế
=============================================================================
"""

# Cấu hình Mosquitto MQTT Broker
MQTT_BROKER_HOST = "127.0.0.1"  # Hoặc IP LAN máy tính: "10.11.201.187"
MQTT_BROKER_PORT = 1883
MQTT_KEEP_ALIVE = 60
MQTT_TOPIC_TELEMETRY = "medical/telemetry"

# Cấu hình Ollama Backend (Local SLM)
OLLAMA_API_URL = "http://localhost:11434/api/chat"
OLLAMA_MODEL_NAME = "qwen2.5:1.5b"

# System Prompt Y tế chuẩn mực cho mô hình Qwen2.5-1.5B-Instruct
SYSTEM_PROMPT_CHATML = (
    "Bạn là Trợ lý AI Y tế Chủ động tại biên cho người cao tuổi Việt Nam. "
    "Nhiệm vụ của bạn là tiếp nhận thông tin hồ sơ bệnh nền, dữ liệu sinh hiệu y sinh IoT "
    "và nội dung thu âm giọng nói, sau đó đưa ra nhận định sơ bộ, phân loại mức cảnh báo "
    "(bắt buộc gán nhãn ngay đầu câu: [CẢNH BÁO: LOW/MEDIUM/HIGH/CRITICAL]) "
    "và hướng dẫn xử trí bước đầu an toàn, kịp thời. "
    "Tuyệt đối không tự ý kê đơn thuốc chuyên sâu."
)

# Ngưỡng sinh hiệu quy chuẩn y tế
VITAL_SIGNS_THRESHOLDS = {
    "bpm": {
        "low_warning": 50,    # Nhịp chậm
        "normal_min": 60,
        "normal_max": 90,
        "high_warning": 100,  # Nhịp nhanh nhẹ
        "critical_high": 125  # Nhịp nhanh nguy kịch
    },
    "spo2": {
        "critical": 90.0,     # Suy hô hấp cấp
        "warning": 93.0,      # Thiếu oxy vừa
        "normal_min": 95.0    # Bình thường an toàn
    }
}
