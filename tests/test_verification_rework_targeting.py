from backend.execution.rework import failure_nodes

ENTRIES = [
    {"node_id": "core", "target_path": "core.py", "deliverable_id": "logic"},
    {"node_id": "api", "target_path": "api.py", "deliverable_id": "handler"},
    {"node_id": "frontend", "target_path": "frontend.html", "deliverable_id": "page"},
    {"node_id": "tests", "target_path": "tests/test_core.py", "deliverable_id": "tests"},
]


def check(**fields):
    return {"case_id": "unittest", "status": "FAIL", "exit_code": 1, "stderr_tail": "", "stdout_tail": "", **fields}


def test_compile_failure_maps_to_producing_node_from_file_path():
    checks = [check(case_id="compile", stderr_tail='File "core.py", line 3\nSyntaxError: invalid syntax')]
    assert failure_nodes(checks, ENTRIES) == ["core"]


def test_contract_failure_uses_explicit_package_node_ids():
    checks = [check(case_id="contract:module", node_ids=["api"], stderr_tail="AssertionError: api failure")]
    assert failure_nodes(checks, ENTRIES) == ["api"]


def test_unittest_failure_traceback_maps_to_called_module_and_keeps_test_only_narrow():
    both = check(stderr_tail='File "tests/test_core.py", line 4\n  File "core.py", line 2\nAssertionError')
    assert set(failure_nodes([both], ENTRIES)) == {"core", "tests"}
    # 仅命中测试文件时返回测试节点（由 imported_nodes 再补被测模块），不再放弃定位触发全量返工。
    test_only = check(stderr_tail='File "tests/test_core.py", line 4\nAssertionError: wrong')
    assert failure_nodes([test_only], ENTRIES) == ["tests"]


def test_windows_backslash_traceback_still_maps_nested_deliverable():
    nested = ENTRIES + [{"node_id": "nested", "target_path": "pkg/core.py", "deliverable_id": "core"}]
    checks = [check(stderr_tail='File "pkg\\core.py", line 7\nAssertionError')]
    assert "nested" in failure_nodes(checks, nested)


def test_unmapped_or_entry_failure_falls_back_to_full_rework():
    assert failure_nodes([check(case_id="entry", stderr_tail="NO_ENTRY_FILE")], ENTRIES) == []
    assert failure_nodes([check(case_id="cold:unittest", stderr_tail="unrelated output")], ENTRIES) == []


def test_passing_checks_require_no_rework_scope():
    assert failure_nodes([{"status": "PASS"}, {"status": "NOT_RUN"}], ENTRIES) == []
