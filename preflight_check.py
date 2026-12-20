import importlib
import inspect
import sys


def check_module_attrs(mod_name: str, required_attrs: list) -> list:
    errors = []
    try:
        mod = importlib.import_module(mod_name)
    except Exception as e:
        return [f"模块 {mod_name} 导入失败: {e}"]
    for attr in required_attrs:
        if not hasattr(mod, attr):
            errors.append(f"模块 {mod_name} 缺少必需属性/函数: {attr}")
    return errors


def check_func_params(mod_name: str, func_name: str, required_params: list) -> list:
    errors = []
    try:
        mod = importlib.import_module(mod_name)
        sig = inspect.signature(getattr(mod, func_name))
        for p in required_params:
            if p not in sig.parameters:
                errors.append(f"{mod_name}.{func_name} 缺少参数: {p}")
    except Exception as e:
        errors.append(f"校验 {mod_name}.{func_name} 签名失败: {e}")
    return errors


def main():
    print("🔍 [Preflight Check V10.0] 正在校验全量双轨模块、候选池、外围适配与函数签名...")
    all_errors = []

    for pkg in ("requests",):
        try:
            importlib.import_module(pkg)
        except ImportError:
            all_errors.append(f"缺少第三方依赖包: {pkg} (请检查 requirements.txt)")

    all_errors.extend(check_module_attrs("config", [
        "LLM_API_KEYS", "LLM_ENDPOINTS", "AGENT_MODEL_ROUTING", "DEFAULT_EVOLUTION_STATE",
        "HOT_LANE_DEFAULTS", "VALUE_LANE_DEFAULTS", "WATCHLIST_CONFIG", "ALLOWED_CHAINS",
        "LEDGER_PATH", "COINGECKO_API_KEY", "TAVILY_API_KEY",
    ]))
    all_errors.extend(check_module_attrs("logger", ["get_logger"]))
    all_errors.extend(check_module_attrs("models", [
        "normalize_project", "normalize_watchlist_item", "migrate_db_to_v10", "project_unique_key", "infer_track_lane",
    ]))
    all_errors.extend(check_module_attrs("watchlist_engine", [
        "fetch_dex_ohlcv_4h", "analyze_kline_structure", "evaluate_value_entry_timing",
        "refresh_watchlist_and_promote", "upsert_watchlist_candidate",
    ]))
    all_errors.extend(check_module_attrs("x_signal_engine", [
        "collect_x_signals", "extract_entities_from_text", "aggregate_mindshare", "match_token_x_signal",
    ]))
    all_errors.extend(check_module_attrs("memory_store", [
        "load_memory", "save_memory", "load_ledger", "save_ledger", "append_closed_trade",
        "record_case", "upsert_playbooks", "retrieve_relevant_context", "shadow_backtest_playbook",
        "update_playbook_performance",
    ]))
    all_errors.extend(check_module_attrs("feishu_db", ["get_records", "add_record", "update_record", "FeishuDB"]))
    all_errors.extend(check_module_attrs("llm_engine", [
        "call_llm", "ask_ai", "extract_json", "fast_hot_evaluate", "deep_value_evaluate", "multi_agent_evaluate", "reset_circuit_breaker",
    ]))
    all_errors.extend(check_module_attrs("job1_track_finder", ["run", "build_potential_sectors_quant"]))
    all_errors.extend(check_module_attrs("job2_project_hunter", [
        "run_job2", "assess_hot_pulse_entry", "calculate_value_fundamental_score", "scan_value_protocol_candidates",
    ]))
    all_errors.extend(check_module_attrs("job3_self_evolver", [
        "run", "apply_dual_track_exit_engine", "optimize_lane_decoupled", "synthesize_verified_rules",
    ]))
    all_errors.extend(check_module_attrs("missed_alpha_retro", ["run", "filter_missed_double_ups", "diagnose_missed_reason"]))
    all_errors.extend(check_module_attrs("daemon_runner", ["run_forever"]))
    all_errors.extend(check_module_attrs("notifier", ["build_dashboard", "load_local_db", "save_local_db"]))

    all_errors.extend(check_func_params("llm_engine", "ask_ai", ["prompt", "role", "json_mode"]))
    all_errors.extend(check_func_params("job2_project_hunter", "run_job2", ["lane"]))
    all_errors.extend(check_func_params("job3_self_evolver", "run", ["skip_llm", "force_evolve"]))
    all_errors.extend(check_func_params("missed_alpha_retro", "filter_missed_double_ups", ["candidates", "existing_projects", "watchlist"]))

    if all_errors:
        print("❌ V10.0 启动前自检发现以下问题:")
        for err in all_errors:
            print(f"   - {err}")
        sys.exit(1)

    print("✅ [Preflight Check V10.0] 全量核心与外围模块接口、签名自检通过！")


if __name__ == "__main__":
    main()
