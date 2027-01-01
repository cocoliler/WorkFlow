"""Contract-driven frontend action catalog and virtual API client.

The frozen engineering contract is the single source of truth for module exports.
This module turns function-style ``export_contracts`` into a small metadata catalog
and renders a dependency-free classic JavaScript client (``FS_API``) that routes all
browser actions through the documented ``POST /api/action`` endpoint while carrying
the action name and declared fields. The host injects the virtual client when a
frontend page references ``frontend/api-client.js``.
"""

from __future__ import annotations

import json


def _definition(contract):
    if isinstance(contract, dict) and isinstance(contract.get("definition"), dict):
        return contract["definition"]
    return contract if isinstance(contract, dict) else {}


def _identifier(value):
    return isinstance(value, str) and bool(value) and value.replace("_", "").replace("-", "").isalnum()


def _fields(values):
    items = []
    for field in values or ():
        if isinstance(field, dict) and isinstance(field.get("name"), str) and _identifier(field["name"]):
            items.append({"name": field["name"], "type": field.get("type", "any"),
                          "required": bool(field.get("required", True)),
                          "description": field.get("description", "")})
    return items


def action_catalog(contract):
    """返回导出函数对应的 action 元数据列表（按名称排序、过滤非法标识符）。"""
    definition = _definition(contract)
    actions = []
    for interface in definition.get("module_interfaces") or ():
        if not isinstance(interface, dict):
            continue
        package = interface.get("package_id")
        for item in interface.get("export_contracts") or ():
            if not isinstance(item, dict) or item.get("kind", "function") != "function":
                continue
            name = item.get("name")
            if not _identifier(name):
                continue
            actions.append({
                "name": name,
                "owner": package if isinstance(package, str) else "",
                "description": item.get("description", ""),
                "fields": _fields(item.get("parameters")),
                "returns": _fields(item.get("returns")),
                "errors": [error for error in item.get("errors") or () if _identifier(error)],
            })
    actions.sort(key=lambda row: row["name"])
    return actions


def _catalog_actions(catalog):
    if isinstance(catalog, list):
        return catalog
    if isinstance(catalog, dict):
        return catalog.get("actions") if isinstance(catalog.get("actions"), list) else []
    return []


def render_api_client(catalog):
    """生成无依赖、经典脚本兼容的 FS_API 客户端；不执行任何网络之外的副作用。"""
    actions = []
    for item in _catalog_actions(catalog):
        if not isinstance(item, dict) or not _identifier(item.get("name")):
            continue
        actions.append({"name": item["name"], "description": item.get("description", ""),
                        "fields": _fields(item.get("fields")),
                        "returns": _fields(item.get("returns")),
                        "errors": [error for error in item.get("errors") or () if _identifier(error)]})
    payload = json.dumps(actions, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return (
        "/* FlowStudio generated API client - routes actions through POST /api/action. */\n"
        "(function (global) {\n"
        "  \"use strict\";\n"
        f"  var ACTIONS = {payload};\n"
        "  var BY_NAME = {};\n"
        "  ACTIONS.forEach(function (action) { BY_NAME[action.name] = action; });\n"
        "  function list() { return Object.keys(BY_NAME); }\n"
        "  function describe(name) { return BY_NAME[name] || null; }\n"
        "  function missingFields(name, payload) {\n"
        "    var action = BY_NAME[name];\n"
        "    if (!action) { return null; }\n"
        "    return action.fields.filter(function (field) {\n"
        "      return field.required && !Object.prototype.hasOwnProperty.call(payload, field.name);\n"
        "    }).map(function (field) { return field.name; });\n"
        "  }\n"
        "  function typeErrors(name, payload) {\n"
        "    var action = BY_NAME[name];\n"
        "    if (!action) { return []; }\n"
        "    var errors = [];\n"
        "    action.fields.forEach(function (field) {\n"
        "      if (!Object.prototype.hasOwnProperty.call(payload, field.name)) { return; }\n"
        "      var value = payload[field.name];\n"
        "      if (value === null || typeof value === 'undefined') { return; }\n"
        "      var type = field.type;\n"
        "      if (type === 'array' && !Array.isArray(value)) { errors.push(field.name + ' 应为数组'); }\n"
        "      else if (type === 'object' && (typeof value !== 'object' || Array.isArray(value))) { errors.push(field.name + ' 应为对象映射'); }\n"
        "      else if (type === 'string' && typeof value !== 'string') { errors.push(field.name + ' 应为字符串'); }\n"
        "      else if (type === 'number' && typeof value !== 'number') { errors.push(field.name + ' 应为数字'); }\n"
        "      else if (type === 'integer' && (typeof value !== 'number' || Math.floor(value) !== value)) { errors.push(field.name + ' 应为整数'); }\n"
        "      else if (type === 'boolean' && typeof value !== 'boolean') { errors.push(field.name + ' 应为布尔值'); }\n"
        "    });\n"
        "    return errors;\n"
        "  }\n"
        "  function call(name, payload) {\n"
        "    if (!BY_NAME[name]) { return Promise.reject(new Error('未知操作：' + name)); }\n"
        "    var body = Object.assign({}, payload || {}, { action: name });\n"
        "    var missing = missingFields(name, body);\n"
        "    if (missing && missing.length) {\n"
        "      return Promise.reject(new Error('缺少必填字段：' + missing.join('、')));\n"
        "    }\n"
        "    var typeErrorsList = typeErrors(name, body);\n"
        "    if (typeErrorsList.length) {\n"
        "      return Promise.reject(new Error('字段类型不符：' + typeErrorsList.join('；')));\n"
        "    }\n"
        "    return fetch('/api/action', {\n"
        "      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)\n"
        "    }).then(function (response) {\n"
        "      return response.json().catch(function () { return null; }).then(function (data) {\n"
        "        if (!response.ok) {\n"
        "          var detail = data && (data.error || data.message);\n"
        "          throw new Error(detail || ('请求失败（HTTP ' + response.status + '）'));\n"
        "        }\n"
        "        return data;\n"
        "      });\n"
        "    });\n"
        "  }\n"
        "  global.FS_API = Object.freeze({ actions: ACTIONS, list: list, describe: describe, call: call });\n"
        "})(typeof window !== 'undefined' ? window : globalThis);\n"
    )
