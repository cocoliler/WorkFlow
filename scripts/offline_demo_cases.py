"""Business scenarios, fixed source and acceptance data for the offline demos."""

LEDGER = {
    "name": "团队费用台账",
    "users": "项目负责人、行政和财务",
    "features": [
        ("载入 6 笔跨月办公费用，并按月份查询",
         "查询 2026-11 时列表显示 4 笔费用，查询 2026-12 时列表显示 2 笔费用。"),
        ("按月份汇总类别金额并比较预算",
         "查看 2026-11 时显示总支出 940 元、预算 1000 元和剩余额度 60 元。"),
        ("登记费用并拦截无效金额和重复编号",
         "登记 80 元交通费后显示余额 −20 元及超预算状态，重复提交时显示重复编号且总额保持 1020 元。"),
    ],
    "sources": {
        "data": """def initial_rows():
    return [
        {"id": "E01", "month": "2026-11", "category": "办公", "amount": 180},
        {"id": "E02", "month": "2026-11", "category": "交通", "amount": 120},
        {"id": "E03", "month": "2026-11", "category": "设备", "amount": 560},
        {"id": "E04", "month": "2026-11", "category": "办公", "amount": 80},
        {"id": "E05", "month": "2026-12", "category": "办公", "amount": 150},
        {"id": "E06", "month": "2026-12", "category": "交通", "amount": 60},
    ]
""",
        "rules": """def monthly_summary(rows, month):
    totals = {}
    for row in rows:
        if row["month"] == month:
            key = row["category"]
            totals[key] = totals.get(key, 0) + row["amount"]
    total = sum(totals.values())
    budget = {"2026-11": 1000, "2026-12": 800}.get(month, 1000)
    return {"total": total, "budget": budget, "remaining": budget - total, "over_budget": total > budget, "categories": totals}
""",
        "app": """def handle(state, request):
    rows = state.get("expenses", initial_rows())
    month = request.get("month", "2026-11")
    action = request.get("action", "summary")
    result = monthly_summary(rows, month)
    if action == "list":
        result = [row for row in rows if row["month"] == month]
    if action == "add":
        amount = request.get("amount", 0)
        reference = request.get("id", "")
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0 or not reference or not request.get("category"):
            result = {"error": "invalid_expense"}
        elif any(row["id"] == reference for row in rows):
            result = {"error": "duplicate_id"}
        else:
            rows.append({"id": reference, "month": month, "category": request["category"], "amount": amount})
            result = monthly_summary(rows, month)
    return {"state": {"expenses": rows}, "result": result}
""",
    },
    "tests": [
        ("monthly-list", [
            ({"action": "list", "month": "2026-12"}, [
                {"id": "E05", "month": "2026-12", "category": "办公", "amount": 150},
                {"id": "E06", "month": "2026-12", "category": "交通", "amount": 60},
            ]),
            ({"action": "list", "month": "2027-01"}, []),
        ]),
        ("budget-dashboard", [
            ({"action": "summary"}, {"total": 940, "budget": 1000, "remaining": 60, "over_budget": False,
                                     "categories": {"办公": 260, "交通": 120, "设备": 560}}),
            ({"action": "summary", "month": "2026-12"}, {"total": 210, "budget": 800, "remaining": 590,
                                                        "over_budget": False, "categories": {"办公": 150, "交通": 60}}),
        ]),
        ("expense-validation", [
            ({"action": "add", "id": "E07", "category": "交通", "amount": 80},
             {"total": 1020, "budget": 1000, "remaining": -20, "over_budget": True,
              "categories": {"办公": 260, "交通": 200, "设备": 560}}),
            ({"action": "add", "id": "E07", "category": "交通", "amount": 80}, {"error": "duplicate_id"}),
            ({"action": "add", "id": "E08", "category": "办公", "amount": -2}, {"error": "invalid_expense"}),
            ({"action": "summary"}, {"total": 1020, "budget": 1000, "remaining": -20,
                                     "over_budget": True, "categories": {"办公": 260, "交通": 200, "设备": 560}}),
        ]),
    ],
}

ROOMS = {
    "name": "会议室预约台",
    "users": "行政人员和项目团队",
    "features": [
        ("提供 3 间会议室与 5 笔预置预约，按时段查询空闲会议室",
         "查询 09:30 至 10:00 时显示 R2，查询 10:00 至 11:00 时显示 R3。"),
        ("支持预约并拦截时间冲突、无效时段和重复编号",
         "预约 R1 的 09:30 至 10:00 时显示时间冲突，预约 R2 同一时段后该时段显示无空闲。"),
        ("支持撤销预约并立即释放空闲时段",
         "撤销 B02 后查询 10:00 至 11:00 时显示 R1 和 R3，重复撤销时显示预约不存在。"),
    ],
    "sources": {
        "data": """def initial_bookings():
    return [
        {"id": "B01", "room": "R1", "start": 540, "end": 600},
        {"id": "B02", "room": "R1", "start": 600, "end": 660},
        {"id": "B03", "room": "R2", "start": 600, "end": 690},
        {"id": "B04", "room": "R3", "start": 540, "end": 600},
        {"id": "B05", "room": "R3", "start": 780, "end": 870},
    ]
""",
        "rules": """def available_rooms(bookings, start, end):
    busy = {row["room"] for row in bookings if row["start"] < end and start < row["end"]}
    return [room for room in ["R1", "R2", "R3"] if room not in busy]
""",
        "app": """def handle(state, request):
    rows = state.get("bookings", initial_bookings())
    action = request.get("action", "available")
    start = request.get("start", 570)
    end = request.get("end", 600)
    reference = request.get("id", "")
    valid = isinstance(start, int) and isinstance(end, int) and 480 <= start < end <= 1080
    if action == "list":
        result = rows
    elif action == "cancel":
        remaining = [row for row in rows if row["id"] != reference]
        result = {"canceled": reference} if len(remaining) != len(rows) else {"error": "not_found"}
        rows = remaining
    elif not valid:
        result = {"error": "invalid_interval"}
    elif action == "book":
        room = request.get("room", "")
        if room not in ["R1", "R2", "R3"] or not reference:
            result = {"error": "invalid_booking"}
        elif any(row["id"] == reference for row in rows):
            result = {"error": "duplicate_id"}
        elif room not in available_rooms(rows, start, end):
            result = {"error": "conflict"}
        else:
            result = {"id": reference, "room": room, "start": start, "end": end}
            rows.append(result)
    else:
        result = available_rooms(rows, start, end)
    return {"state": {"bookings": rows}, "result": result}
""",
    },
    "tests": [
        ("availability", [
            ({"action": "available", "start": 570, "end": 600}, ["R2"]),
            ({"action": "available", "start": 600, "end": 660}, ["R3"]),
            ({"action": "available", "start": 690, "end": 720}, ["R1", "R2", "R3"]),
        ]),
        ("booking-rules", [
            ({"action": "book", "id": "B06", "room": "R1", "start": 570, "end": 600}, {"error": "conflict"}),
            ({"action": "book", "id": "B06", "room": "R2", "start": 600, "end": 570}, {"error": "invalid_interval"}),
            ({"action": "book", "id": "B06", "room": "R2", "start": 570, "end": 600},
             {"id": "B06", "room": "R2", "start": 570, "end": 600}),
            ({"action": "available", "start": 570, "end": 600}, []),
            ({"action": "book", "id": "B06", "room": "R3", "start": 660, "end": 720}, {"error": "duplicate_id"}),
        ]),
        ("cancel-and-recheck", [
            ({"action": "cancel", "id": "B02"}, {"canceled": "B02"}),
            ({"action": "available", "start": 600, "end": 660}, ["R1", "R3"]),
            ({"action": "cancel", "id": "B02"}, {"error": "not_found"}),
        ]),
    ],
}

CASES = (LEDGER, ROOMS)
