# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""BacktestControl — pause / resume / stop / speed semantics for the watched replay."""

import threading

from src.backtest_control import BacktestControl


def test_initial_state_is_running():
    c = BacktestControl(delay=0.2)
    assert c.state == "running"
    assert not c.should_stop()
    assert c.delay == 0.2
    c.wait_if_paused()  # running -> must return immediately (no hang)


def test_pause_resume_toggles_state():
    c = BacktestControl()
    c.pause()
    assert c.state == "paused"
    c.resume()
    assert c.state == "running"


def test_set_speed_validates_and_clamps():
    c = BacktestControl()
    c.set_speed(0.5)
    assert c.delay == 0.5
    c.set_speed("not-a-number")
    assert c.delay == 0.5      # bad input ignored, keeps last good value
    c.set_speed(-3)
    assert c.delay == 0.0      # negative clamped to 0 (full speed)


def test_stop_unblocks_a_paused_loop():
    c = BacktestControl()
    c.pause()
    released = threading.Event()

    def worker():
        c.wait_if_paused()     # should block until stop() is called
        released.set()

    t = threading.Thread(target=worker)
    t.start()
    assert not released.wait(0.2)   # still blocked while paused
    c.stop()
    assert released.wait(1.0)       # stop() releases the paused loop
    t.join(1.0)
    assert c.should_stop()


def test_progress_and_snapshot():
    c = BacktestControl(delay=0.3)
    c.progress(3, 10)
    assert c.snapshot() == {"state": "running", "cur": 3, "total": 10, "delay": 0.3, "cur_date": None}
    c.progress(4, 10, "2024-03-04")               # the replay's current date rides along
    assert c.snapshot()["cur_date"] == "2024-03-04"
    c.done()
    assert c.snapshot()["state"] == "done"
