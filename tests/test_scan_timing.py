from app.api import next_scan_wait

TF = 4 * 3600
C = 1_797_840_000  # 一根 4H 收盤時間


def test_wakes_right_after_close():
    assert next_scan_wait(C - 100, TF, 300) == 110      # 收盤前 100 秒 → 收盤後 10 秒醒
    assert next_scan_wait(C + 3, TF, 300) == 7          # 剛收盤 3 秒 → 等到 +10 秒


def test_normal_interval_otherwise():
    assert next_scan_wait(C + 45, TF, 300) == 300       # 收盤那輪掃完 → 照舊 5 分鐘
    assert next_scan_wait(C - 1000, TF, 300) == 300
