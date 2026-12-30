import unittest

from mobile_app.backend.measurement_readout import HEART_RATE, SPO2, measurement_readout, requested_measurements


SPOKEN_READOUT = (
    "Ờ mình chuẩn bị đi tập thể dục thì mình muốn xem được là số đo nhịp nhịp tim "
    "hiện tại của mình là bao nhiêu"
)
REPEATED_READOUT = (
    "Mình chuẩn bị đi tập thể dục thì mình muốn xem là số đo hiện tại của nhịp tim mình là bao nhiêu "
    "bạn có thể gửi số đo nhịp tim của cho mình để xem được không"
)


class MeasurementReadoutTests(unittest.TestCase):
    def test_explicit_reads_and_exclusions(self):
        cases = {
            SPOKEN_READOUT: (HEART_RATE,),
            REPEATED_READOUT: (HEART_RATE,),
            "Gửi số đo hiện tại của SpO₂ cho tôi xem được không?": (SPO2,),
            "Gửi số đo hiện tại của SpO₂ cho tôi để xem được không?": (SPO2,),
            "Số đo hiện tại của nhịp tim mình là bao nhiêu?": (HEART_RATE,),
            "Nhịp tim hiện tại của mình là bao nhiêu?": (HEART_RATE,),
            "SpO₂ hiện tại của tôi là bao nhiêu?": (SPO2,),
            "Ờ tôi đang ngồi nghỉ lát nữa mới đi bộ app hãy đọc giúp tôi là số nhịp tim "
            "của phiên này thôi tôi chưa cần xem spo hai": (HEART_RATE,),
            "Đọc nhịp tim thôi, tôi chưa cần xem spo hai.": (HEART_RATE,),
            "Không cần đọc SpO₂, chỉ đọc nhịp tim.": (HEART_RATE,),
            "Đừng đọc nhịp tim, cho tôi xem SpO₂.": (SPO2,),
            "Cho tôi biết nhịp tim và SpO₂, bỏ qua nhịp tim.": (SPO2,),
            "Cho tôi xem SpO2 được không?": (SPO2,),
            "Đọc nhịp tim và độ bão hòa ôxy": (HEART_RATE, SPO2),
            "Bạn có thể cho tôi xem số vừa đo được không?": (HEART_RATE, SPO2),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(requested_measurements(text), expected)

    def test_non_readout_requests_are_ambiguous_or_need_assessment(self):
        cases = [
            SPOKEN_READOUT + " và xem có ổn không",
            SPOKEN_READOUT + " nhưng bây giờ tôi thấy khó thở",
            REPEATED_READOUT + " và số đó có ổn không",
            REPEATED_READOUT + " vì tôi đang thấy đau ngực",
            "Tôi chuẩn bị đi tập thể dục, nhịp tim bao nhiêu là bình thường?",
            "SpO₂ của mẹ tôi là bao nhiêu?",
            "Đọc giúp tôi nhịp tim xem có ổn không.",
            "Đọc nhịp tim rồi cho tôi biết có sao không.",
            "Cho xem SpO₂, thấp không?",
            "Đọc nhịp tim, số này cao không?",
            "Nhịp tim có bình thường không?",
            "Đọc giúp tôi nhịp tim, tôi đang thấy đau ngực.",
            "Tôi thấy chóng mặt, đọc nhịp tim giúp tôi.",
            "Đọc SpO₂, tôi thấy hụt hơi và đứng không vững.",
            "Đọc lại nhịp tim của ngày hôm qua.",
            "Tôi chưa cần xem SpO₂.",
            "Chỉ đọc nhịp tim nhưng cho xem SpO₂.",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(requested_measurements(text), ())

    def test_readout_uses_only_requested_value_from_snapshot(self):
        result = measurement_readout(
            {"speech_text": "Đọc nhịp tim thôi.", HEART_RATE: 78, SPO2: 96.7},
            simulated=True,
        )
        self.assertEqual(result["action"], "read_measurement")
        self.assertIsNone(result["inference_backend"])
        self.assertEqual(result["requested_measurements"], [HEART_RATE])
        self.assertEqual(result["delivered_output"]["recommendation"], "Nhịp tim mô phỏng của phiên này là 78 nhịp/phút ạ.")
        self.assertIsNone(result["delivered_output"]["follow_up_question"])

    def test_missing_value_and_local_decimal_format(self):
        result = measurement_readout(
            {"speech_text": "Đọc nhịp tim và SpO₂.", HEART_RATE: None, SPO2: 96.7},
            simulated=False,
        )
        self.assertEqual(
            result["delivered_output"]["recommendation"],
            "Phiên này chưa có số đo nhịp tim, bác ạ. SpO₂ của phiên này là 96,7% ạ.",
        )
