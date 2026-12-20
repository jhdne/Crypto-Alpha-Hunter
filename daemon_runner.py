# daemon_runner.py - V10.0 可选常驻轻量调度器（本地/VPS可用，GitHub Actions 模式仍由 run_hunter.yml 驱动）
import argparse
import signal
import time
import config
from logger import get_logger

log = get_logger("daemon_runner")
_RUNNING = True


def _handle_signal(signum, frame):
    global _RUNNING
    log.info("收到退出信号 (%s)，将在本轮结束后安全停止...", signum)
    _RUNNING = False


def run_forever(once: bool = False):
    import job1_track_finder
    import job2_project_hunter
    import job3_self_evolver
    import missed_alpha_retro

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    scan_sec = max(60, config.SCAN_INTERVAL_MINUTES * 60)
    evolve_sec = max(300, config.EVOLVE_INTERVAL_MINUTES * 60)
    track_sec = max(600, config.TRACK_INTERVAL_MINUTES * 60)
    missed_sec = max(1800, config.MISSED_ALPHA_INTERVAL_MINUTES * 60)

    last_scan = 0.0
    last_evolve = 0.0
    last_track = 0.0
    last_missed = 0.0

    log.info(
        "🚀 启动 V10.0 双轨常驻调度器 | 扫盘:%dm | 进化:%dm | 赛道:%dm | 漏网复盘:%dm",
        config.SCAN_INTERVAL_MINUTES,
        config.EVOLVE_INTERVAL_MINUTES,
        config.TRACK_INTERVAL_MINUTES,
        config.MISSED_ALPHA_INTERVAL_MINUTES,
    )

    while _RUNNING:
        now = time.time()

        if now - last_track >= track_sec:
            try:
                job1_track_finder.run()
            except Exception as e:
                log.warning("Job1 赛道雷达异常: %s", e)
            last_track = time.time()

        if now - last_evolve >= evolve_sec:
            try:
                job3_self_evolver.run()
            except Exception as e:
                log.warning("Job3 进化回测异常: %s", e)
            last_evolve = time.time()

        if now - last_scan >= scan_sec:
            try:
                job2_project_hunter.run_job2()
            except Exception as e:
                log.warning("Job2 双轨狙击异常: %s", e)
            last_scan = time.time()

        if now - last_missed >= missed_sec:
            try:
                missed_alpha_retro.run()
            except Exception as e:
                log.warning("Missed Alpha 漏网复盘异常: %s", e)
            last_missed = time.time()

        if once:
            break
        time.sleep(15)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Crypto Alpha Hunter V10.0 常驻调度器")
    parser.add_argument("--once", action="store_true", help="仅执行一轮完整任务后退出")
    args = parser.parse_args()
    run_forever(once=args.once)
