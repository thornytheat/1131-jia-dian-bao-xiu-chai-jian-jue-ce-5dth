from __future__ import annotations

import argparse
import json
import re
from hashlib import sha256
from pathlib import Path
from threading import Lock

from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge, UnsupportedMediaType

from .pipeline import run

MODULES = (('warranty_claims', '保修单'), ('model_aliases', '机型映射'), ('repair_cohorts', '返修样本'), ('claim_cost_model', '成本拟合'), ('parts_authorization', '配件授权'), ('service_balance', '维修结算'))
application = Flask(__name__, static_folder="web/static", template_folder="web/templates")
application.config["MAX_CONTENT_LENGTH"] = 8192
application.json.sort_keys = False
application.json.sort_keys = False
_initial_snapshot = None
_initial_lock = Lock()


def snapshot(capacity=None, shift_minutes=None, **schedule_options):
    business_result = run(capacity, shift_minutes=shift_minutes, **schedule_options)
    if len(business_result["stages"]) != len(MODULES):
        raise RuntimeError("运行证据缺少业务环节")
    content = json.dumps(business_result, ensure_ascii=False, allow_nan=False, sort_keys=True)
    return {**business_result, "run_id": sha256(content.encode()).hexdigest()[:12]}


def initial_snapshot():
    global _initial_snapshot
    with _initial_lock:
        if _initial_snapshot is None:
            _initial_snapshot = snapshot()
    return _initial_snapshot


def parse_capacity(value):
    if type(value) is not int or not 1 <= value <= 100:
        raise ValueError("请输入 1 到 100 之间的整数")
    return value


MINUTE_FIELDS = {
    "shift_minutes", "work_minutes", "worktime_minutes", "working_minutes",
    "available_minutes", "remaining_minutes", "remaining_work_minutes",
    "work_minute_budget", "capacity_minutes", "minute_capacity", "minutes_cap",
    "shift_capacity_minutes", "workstation_minutes", "station_minutes",
    "inspection_minutes", "schedule_minutes", "minutes", "time_budget",
    "time_budget_minutes", "shift_capacity", "schedule_capacity",
    "work_time_budget", "minute_budget", "max_minutes",
}
HOUR_FIELDS = {"shift_hours", "work_hours", "working_hours", "available_hours", "remaining_hours", "capacity_hours", "hours"}


def parse_shift_option(key, value):
    if value is None:
        return None
    if key in HOUR_FIELDS:
        if type(value) not in (int, float) or isinstance(value, bool) or not 0 <= value <= 10**9:
            raise ValueError("当班工时规则无效")
        return int(value * 60)
    if type(value) is not int or not 0 <= value <= 10**9:
        raise ValueError("当班工时规则无效")
    return value


@application.get("/")
def index():
    return render_template("index.html", modules=MODULES)


@application.get("/health")
def health():
    return jsonify(status="ok", service="warrantycost")


@application.get("/api/overview")
def overview():
    return jsonify(initial_snapshot())


@application.post("/api/scenario")
def scenario():
    try:
        body = request.get_json()
        if not isinstance(body, dict):
            raise ValueError("请提交 JSON 对象")
        if not body:
            raise ValueError("请提交 capacity 或当班工时规则")
        options = {}
        capacity = None
        if "capacity" in body:
            capacity = parse_capacity(body["capacity"])
        for key, value in body.items():
            if key == "capacity" or value is None:
                continue
            if key in MINUTE_FIELDS | HOUR_FIELDS:
                parsed = parse_shift_option(key, value)
                if key in HOUR_FIELDS:
                    options["shift_minutes"] = parsed
                else:
                    options[key] = parsed
            elif isinstance(value, dict):
                options[key] = value
            else:
                # 保留前向兼容的规则别名；run 会识别已知键并忽略未知键。
                options[key] = value
        result = snapshot(capacity, **options)
    except (BadRequest, UnsupportedMediaType, ValueError):
        return jsonify(code="INVALID_SCENARIO", message="请输入有效备件额度和非负整数当班工时"), 400
    return jsonify(result)


def _scenario_options_from_request():
    if request.method == "POST":
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            body = {}
    else:
        body = {key: value for key, value in request.args.items()}
    options = {}
    capacity = None
    if body.get("capacity") is not None:
        raw_capacity = body["capacity"]
        capacity = parse_capacity(int(raw_capacity)) if isinstance(raw_capacity, str) else parse_capacity(raw_capacity)
    for key, value in body.items():
        if key == "capacity" or value is None:
            continue
        if key in MINUTE_FIELDS | HOUR_FIELDS:
            if isinstance(value, str):
                raw_value = float(value) if key in HOUR_FIELDS else int(value)
            else:
                raw_value = value
            parsed = parse_shift_option(key, raw_value)
            options["shift_minutes" if key in HOUR_FIELDS else key] = parsed
        else:
            options[key] = value
    return capacity, options


@application.route("/api/schedule", methods=("GET", "POST"))
@application.route("/api/schedules", methods=("GET", "POST"))
@application.route("/api/shift-schedule", methods=("GET", "POST"))
@application.route("/api/workstation-schedule", methods=("GET", "POST"))
@application.route("/api/workstations", methods=("GET", "POST"))
@application.route("/api/inspection-schedule", methods=("GET", "POST"))
def schedule_api():
    try:
        capacity, options = _scenario_options_from_request()
        result = snapshot(capacity, **options)
    except (BadRequest, UnsupportedMediaType, ValueError):
        return jsonify(code="INVALID_SCENARIO", message="请输入有效备件额度和非负整数当班工时"), 400
    return jsonify({**result, **result["shift_schedule"]})


@application.get("/api/stages/<module>")
def stage_evidence(module):
    positions = {slug: index for index, (slug, _) in enumerate(MODULES)}
    if module not in positions or not re.fullmatch(r"[a-z_]+", module):
        return jsonify(code="UNKNOWN_STAGE", message="找不到该业务环节"), 404
    raw_capacity = request.args.get("capacity")
    options = {}
    for key in MINUTE_FIELDS | HOUR_FIELDS:
        raw = request.args.get(key)
        if raw is None:
            continue
        try:
            value = float(raw) if key in HOUR_FIELDS else int(raw)
            parsed = parse_shift_option(key, value)
            if key in HOUR_FIELDS:
                options["shift_minutes"] = parsed
            else:
                options[key] = parsed
        except (TypeError, ValueError):
            return jsonify(code="INVALID_SCENARIO", message="当班工时规则无效"), 400
    try:
        if raw_capacity is None:
            result = initial_snapshot() if not options else snapshot(None, **options)
        else:
            result = snapshot(parse_capacity(int(raw_capacity)), **options)
    except ValueError:
        return jsonify(code="INVALID_SCENARIO", message="请输入 1 到 100 之间的整数"), 400
    return jsonify(run_id=result["run_id"], **result["stages"][positions[module]])


@application.errorhandler(RequestEntityTooLarge)
def request_too_large(_error):
    return jsonify(code="REQUEST_TOO_LARGE", message="请求内容超出 8 KiB"), 413


def main():
    parser = argparse.ArgumentParser(description="家电保修拆检决策")
    commands = parser.add_subparsers(dest="command", required=True)
    evaluate = commands.add_parser("evaluate", help="执行本地样例并输出业务证据")
    evaluate.add_argument("--capacity", type=int)
    evaluate.add_argument("--shift-minutes", "--work-minutes", dest="shift_minutes", type=int)
    evaluate.add_argument("--output", type=Path)
    serve = commands.add_parser("serve", help="启动浏览服务")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.command == "serve":
        from waitress import serve as serve_wsgi
        initial_snapshot()
        serve_wsgi(application, host="0.0.0.0", port=args.port)
        return
    try:
        capacity = parse_capacity(args.capacity) if args.capacity is not None else None
    except ValueError as error:
        parser.error(str(error))
    output = json.dumps(snapshot(capacity, shift_minutes=args.shift_minutes), ensure_ascii=False, indent=2, allow_nan=False)
    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    else:
        print(output)


if __name__ == "__main__":
    main()
