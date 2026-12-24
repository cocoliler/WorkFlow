"""Conservative scope checks shared by candidate writers, patches and freezing."""
from collections.abc import Mapping
import re
import unicodedata


def _text(value):
    return " ".join(unicodedata.normalize("NFKC", value).split()).rstrip("。.!！?？；;")


def _topics(value):
    # Only use vocabulary to flag an *unanchored positive capability*, never
    # to discard/merge similar requirements or infer equivalent permissions.
    value = re.sub(r"用户|系统|允许|支持|可以|能够|需要|提供|功能|新增|使用|首版|管理员|员工|成员|访客|实现|必须|选择|相关", " ", value)
    tokens = set(re.findall(r"[a-z][a-z0-9_]{2,}", value.lower()))
    for word in re.findall(r"[\u3400-\u9fff]+", value):
        tokens.update(word[i:i+2] for i in range(len(word)-1))
    return tokens


def _withdrawn(rid, users):
    # A model's change reason is not a user authorization. Match the entire ID.
    pattern = r"(?:请)?(?:撤销|取消|删除|移除)\s*(?:需求\s*)?[`「]?" + re.escape(rid) + r"[`」]?[。！!]?"
    return any(re.fullmatch(pattern, line.strip()) for line in (users or {}).values())


# A simulated passive state describes the test fixture, not a permission.
# Match the entire condition so a separate positive action still gets checked.
_SIMULATED_STATE = re.compile(
    r"(?:若|如果|当|假如)模拟(?:环境|场景|条件|过程)?允许[^，。；、]{1,24}被(?:部分|意外|提前|重复)?"
    r"(?:改写|覆盖|清空|删除|破坏|截断|重置|中断)(?:时)?[。.]?"
)


def _capabilities(line):
    for clause in re.split(r"[。；;，,\n]", line):
        if _SIMULATED_STATE.fullmatch(clause.strip()):
            continue
        if re.search(r"不(?:可|允许|支持|提供|需要)|禁止|拒绝|无需|不得|失败|异常", clause):
            continue
        marker = re.search(r"可(?:以)?(?=使用|进行|发起|查看|创建|导出|购买)|支持|提供|(?<![不无])(?:增加|新增|开通)|允许|必须实现|应实现|要求实现", clause)
        if marker:
            yield clause[marker.end():]
        elif re.match(r"^(?:用户|管理员|员工|访客|成员)在.+", clause):
            yield clause


def _strengthens_optional(evidence, statements):
    """Only compare an explicit optional action to the same standalone action."""
    def clauses(lines):
        return {part.strip() for line in lines for part in re.split(r"[，,。；;：:\n]", line)}

    sources = clauses(evidence)
    optional = {m[1] for text in sources
                if (m := re.fullmatch(r"(?:本版|首版|用户)?(?:不要求|不强制(?:要求)?)([^？?]{2,80})", text))}
    if not optional:
        return False
    claims = clauses(statements)
    for action in optional:
        hard = {prefix + action for prefix in ("不", "不得", "禁止", "必须", "强制")}
        if hard.intersection(claims) - sources:
            return True
    return False


def _single_control(rows):
    """Identify a sole action surrounded only by passive states with shared evidence."""
    if len(rows) < 2 or not any(re.search(r"按钮|按键|开关", row["text"]) for row in rows):
        return None
    action = None
    for row in rows:
        text = _text(row["text"])
        if re.search(r"手动|权限|可选择|管理员|导出|导入|独立|或可", text):
            return None
        if re.search(r"点击|单击|点按|按下", text):
            if action:
                return None
            action = row
        elif not (re.search(r"(?:显示|展示|可见).*(?:按钮|按键|开关)", text)
                  or re.search(r"^(?:页面|应用|文件)?(?:刷新|重载|重启|重新打开).{0,16}(?:回到|从|恢复|重置|归零|清空)", text)
                  or re.fullmatch(r"(?:页面|应用)?不(?:保存|持久化)(?:任何)?数据", text)):
            return None
    if action and any(all(seq in row.get("source_seqs", ()) for row in rows)
                      for seq in action.get("source_seqs", ())):
        return action["id"]


def _detached_condition(rows):
    """Ask the writer to retain the condition on its unique owner. Never drop a row."""
    if rid := _single_control(rows):
        return (f"仅有一个独立操作 {rid}，请只保留这一条需求，初始显示、操作结果和重开状态"
                "均写入其验收，保留所有数值、来源和模块引用，禁止存储等条件同时保留为约束")
    for item in rows:
        text = _text(item["text"])
        if not re.search(r"^.{1,18}(?:时|后|则)", text) or re.search(r"手动|权限|用户可|管理员|人工|独立", text):
            continue
        retry = re.match(r"^([\u4e00-\u9fff]{2,8})(?:失败|超时)(?:时|后).*(?:重试|重传)", text)
        owners = [row for row in rows if row is not item and (
            (retry and retry[1] in row["text"] and not re.search(r"失败|超时|禁止|不得", row["text"]))
            or any(_text(line) == text for line in row.get("acceptance_criteria", ()))
        )]
        if len(owners) == 1:
            return (f"{item['id']} 是 {owners[0]['id']} 的补充条件，请保留全部条件、验收、来源及模块，"
                    "合并到该行为的 acceptance_criteria，独立操作须写明不同的触发者或结果")
    return None


RAW_INPUT_HINT = (
    "半角数字格式与不去空格同时生效。直接对原文校验，含空格无效。"
    "先完整匹配字符和位数，再解析并判断范围。前导零是数字，空格不是数字；不得先 trim、隐式转换或忽略空格。"
    "议题中的测试输入不等于合法样本。用用户的格式原文和验收例子表达，不另写正则或代码。"
)
_SPACES = re.compile(r"(?:允许|接受|支持)(?:前导零(?:和|与|及|、))?(?:首尾|前后|前导|尾部)?空格")


def raw_numeric_grammar(users):
    original = "。".join("".join(text.split()) for text in users.values())
    return not _SPACES.search(original) and any(
        re.search(r"(?:格式为|仅允许|只接受)[^，。；]{0,48}半角数字[^。；]{0,25}[，,]不(?:去|去除|清除)(?:首尾|前后)?空格", text)
        for text in re.split(r"[。；;\n]", original)
        if not re.search(r"是否|改为|取消|撤销|不要|禁止|不再|不得|不应|不能|[?？]", text))


def explicit_input_format(users):
    """A single unambiguous format statement, preserved as data in the first draft request."""
    if len(users) != 1 or not raw_numeric_grammar(users):
        return None
    text = next(iter(users.values()))
    if re.search(r"改为|不再|撤销|如果|是否|可否|[?？]", text):
        return None
    clauses = [s.strip() for s in re.split(r"[。；;\n]", text) if re.search(
        r"(?:^|[，,])格式为可选半角负号和 *[0-9]+ *(?:至|到) *[0-9]+ *位半角数字[，,]允许前导零[，,]不去空格$", s)]
    return clauses[0] if len(clauses) == 1 and len(clauses[0]) <= 160 else None


def missing_input_format(rows, users):
    # Check for lost qualifiers only. An apparent match is not approval:
    # contradictions and changed behavior still go to both reviewers.
    source = explicit_input_format(users)
    if not source:
        return False
    lines = [s for row in rows for s in (row["text"], *row.get("acceptance_criteria", ()))]
    requirements = "。".join(lines)
    limits = re.search(r"([0-9]+) *(?:至|到) *([0-9]+) *位半角数字", source)
    return not (re.search(r"半角(?:负号|减号)|ASCII *负号", requirements, re.I)
                and re.search(r"(?<![0-9])" + limits[1] + r" *(?:至|到|[-~–—]) *" + limits[2]
                              + r" *位(?:的)?半角数字", requirements)
                and re.search(r"前导(?:零|0)", requirements)
                and re.search(r"不(?:自动)?(?:去|去除|清除|移除|忽略|剔除| *trim)(?:首尾|前后)?空格"
                              r"|保留(?:原始)?空格[，,]?不(?:执行|进行|做)? *trim\b"
                              r"|空格(?:直接参与校验[，,])?不被(?:自动)?去除", requirements, re.I))


def removes_spaces(text):
    for part in re.split(r"[，,。；;\n]", text):
        if re.search(r"不|禁|无需|未|无效|拒绝|避免|错误|[?？]", part):
            continue
        if re.search(r"(?:去除|忽略|清除|移除|剔除)(?:这些|所有|前后|首尾|两端)?(?:的)?空格|(?:先|自动|使用|进行|调用|\.)\s*trim\b", part, re.I):
            return True
    return False


def _accepts_spaced_number(text):
    # Only a positive verdict on a literal padded number or an explicit
    # whitespace case. Mentioning it as a boundary example is not approval.
    for clause in re.split(r"[。；;\n]|[，,](?=(?:用户)?输入\s*['“‘])", text):
        for part in re.split("[，,]", clause):
            # A later qualification must not hide an explicit allowance.
            part = re.split(r"但(?:不|仍|仅)", part, maxsplit=1)[0]
            if re.search(r"不|禁止|错误|反例|避免|勿|无效|拒绝|[?？]", part):
                continue
            if _SPACES.fullmatch(part.strip()) or re.search(r"(?:允许|接受|支持)前导零(?:、[\w -]{1,14}){0,4}(?:和|与|及|、)空格", part):
                return True
        # An "otherwise invalid" branch does not negate accepting the first
        # branch on numeric range alone. A separate format check can still reject it.
        if not re.search(r"不含|不包含|无空格|避免|勿|错误|格式|匹配", clause):
            clause = re.sub(r"时[，,]若数值在(?:范围内|[\[（(]-?\d+ *[,，] *-?\d+[\]）)])"
                            r"(?:且为整数)?则有效[，,]否则无效$", "时判为有效", clause)
        # Strip the negated predicate alone. In particular, "无法通过校验"
        # cannot count as a positive instance of "通过校验".
        clause = re.sub(r"(?:无法|未能?|没有|不(?:会|能|可|得|应当?|再)?) *(?:通过校验|校验通过|换算成功)", "", clause)
        if re.search(r"无效|非法|不应|不可|不能|禁止|反例|错误示例|不(?:再)?(?:允许|通过|接受|视为)|拒绝|失败|[?？]", clause):
            continue
        if re.search(r"不(?:能|应|得)(?:认为|判为|判定为|声称|说|写成)?[^，,。]{0,12}不报错|不是不报错|不能不提示", clause):
            continue
        if (re.search(r"""(?:含|包含)(?:前导|尾部|前后|首尾)?空格|['"“‘](?: +-?[0-9]+ *|-?[0-9]+ +|[0-9]+ +[0-9]+)['"”’]""", clause)
                and re.search(r"(?:判定|视|认定|验证|算)(?:为|作)?(?:有效|合法)|校验通过|通过校验|换算成功"
                              r"|(?:->|→|判为) *(?:有效|合法)|(?:应|可|直接)显示 *-?[0-9]"
                              r"|(?:不|不会|无需)(?:报错|提示错误|显示错误)|无错误提示"
                              r"|(?:解析|转换)为 *-?[0-9]+ *(?:并|后)(?:显示|输出|返回)", clause)):
            return True
    return False


def outline_input_conflict(output):
    """Check positive assertions that will be shown to other roles, not open questions."""
    def visit(value, path):
        if isinstance(value, str):
            if removes_spaces(value) or _accepts_spaced_number(value):
                return path
        elif isinstance(value, list):
            for i, child in enumerate(value):
                if conflict := visit(child, f"{path}/{i}"):
                    return conflict
        elif isinstance(value, dict):
            for key in ("text", "description", "action", "outcome", "steps", "acceptance_criteria"):
                if key in value and (conflict := visit(value[key], f"{path}/{key}")):
                    return conflict
        return None

    for key in ("plain_summary", "text"):
        if conflict := visit(output.get(key), key):
            return conflict
    for section in ("assumptions", "constraints", "modules", "goals", "business_flows", "scope_in", "boundaries"):
        if conflict := visit(output["content"].get(section), "content/" + section):
            return conflict
    return None


UPSTREAM_HINT = (
    "上游已提供的数据作为输入。传输方式未定时保留为待定实现，不单独立项，也不把它作为讨论重点。"
    "刷新时显示最新状态只描述观察结果。不得把角色提出的同步周期、自动停服或失败次数写成要求或共识。"
    "只沿用用户明确指定的机制。"
)


def upstream_inputs(users):
    text = "。".join(users.values())
    return bool(re.search(r"由(?:已有|现有|上游|外部|既有)系统(?:已)?提供", text)
                and not re.search(r"改由|撤销|尚未|不再提供|不提供|[?？]", text))


def _adds_upstream_policy(line, source):
    for part in re.split(r"[，,]", line):
        if re.search(r"不(?:采用|做|用|需要|引入|要求|设|启用)|未确认|未定|待定|待确认|无需|不代表|备选|建议", part):
            continue
        if (not re.search(r"同步|轮询|拉取|推送", source)
                and re.search(r"(?:定时|周期(?:性)?|每.{1,16})(?:轮询|同步|拉取)", part)):
            return True
        if (not re.search(r"停服|暂停服务|停止接受|拒绝新", source)
                and re.search(r"(?:源端|上游|同步|拉取).{0,12}失败.{0,10}(?:暂停服务|停服|停止接受|拒绝新)", part)):
            return True
    return False


def sqlite_only(users):
    text = " ".join(users.values())
    return bool(re.search("SQLite", text, re.I) and not re.search(
        r"MySQL|Postgre(?:s|SQL)|MariaDB|SQL Server|Oracle|改为|撤销|不使用|禁止使用|是否|[?？]", text, re.I))


SQLITE_HINT = (
    "SQLite 同一时间只有一个写入者，不支持按行加锁。不要引入锁语法、隔离级别或额外组件。"
    "如需防止并发重复占用，可建议在事务中按空闲条件原子写入，用受影响行数区分成功与冲突，"
    "冲突时不覆盖已有记录。只在用户已要求互斥时讨论此方案，验收只写可见结果。"
)
RELOAD_HINT = "操作成功后再刷新是另一个触发步骤。保留刷新前后的状态，勿把恢复读取能力或刷新变成自动动作。"


STORED_VALUE_HINT = (
    "原值未变指同一存储值在写入前后未变。编辑区是另一个对象，即使编辑值不同，该条件也可能成立。"
    "沿用原文的条件与验收顺序，区分失败当下的编辑值和后来重新加载的存储值，不添比较分支。"
)
# Compare the subjects, not just the words “unchanged” and “equal”.
# Scenario labels inside parentheses name the two values, not a new rule.
_VALUE_LABEL = r"(?:[（(][\w.+-]{1,32}[）)])?"
_EDITOR = r"(?:当前)?(?:编辑|输入)(?:框|区)?(?:中的?|的)?(?:当前)?(?:内容|值|文本)?" + _VALUE_LABEL
_STORED = (r"(?:上次|原|旧|本地)?(?:已)?(?:存储|保存)(?:中的?|的)?(?:原|旧)?(?:内容|值|文本)?"
           + _VALUE_LABEL)
_EDIT_COMPARISON = re.compile(
    _EDITOR + r"(?:(?:等于|等同于)" + _STORED + r"|(?:与|和|为)" + _STORED
    + r"(?:[，,](?:若|如果|当)(?:二者|两者)?)?(?:字符串)?(?:完全)?(?:不?一致|不?相同|相等|不同|不?匹配))")


def unchanged_storage(users):
    source = "。".join("".join(s.split()) for s in users.values())
    return bool(re.search(r"(?:写入|保存)[^。；]{0,24}(?:失败|拒绝)[^。；]{0,48}(?:若|当|如果)原值未变", source)
                and not (_EDIT_COMPARISON.search(source) or re.search(r"撤销|改为|不再要求|[?？]", source)))


def specified_reload(users):
    """Recovery is a precondition only when the user supplies both the condition and the next action."""
    return unchanged_storage(users) and not any(
        re.search(r"必须确认|需确认|权限|授权|审批|隐私|敏感|保密|安全|自动刷新|写回|清空存储|再次保存", s)
        for s in users.values()
    ) and any(re.search(r"(?:若|当|如果)原值未变[，,]刷新(?:后)?恢复", s)
              and re.search(r"恢复读取后刷新(?:页面)?(?:显示|恢复)", s) for s in users.values())


def separate_reload(users):
    """A later observation after saving need not happen automatically."""
    source = "。".join("".join(text.split()) for text in users.values())
    return not re.search(r"自动刷新|保存即刷新|触发(?:页面)?刷新|改为|撤销|取消该|是否|[?？]", source) and any(
        re.search(r"(?:保存|提交)成功后(?:再|用户|手动|主动|重新)?刷新", part)
        and not re.search(r"不要|禁止|不再|不得|不应|不能", part)
        for part in re.split(r"[。；;\n]", source))


UNSAVED_HINT = (
    "区分未保存和保存成功。未保存就刷新，按用户原句恢复上次成功保存的内容。"
    "如有写入失败，保留编辑仅描述当时的状态。目标、全局验收和每条需求都要核对。"
)


def saved_on_reload(users):
    """Use an explicit user rule. Never infer the unsaved path from a write failure."""
    if len(users) != 1:
        return False
    source = next(iter(users.values()))
    return not re.search(r"改为|撤销|自动保存|自动暂存|不再|是否|[?？]", source) and any(
        re.fullmatch(r"(?:用户)?输入未保存(?:的)?内容后刷新(?:页面)?(?:仍)?(?:显示|恢复)上次(?:成功)?保存的内容",
                     clause.strip())
        for clause in re.split(r"[。；;\n]", source))


def _keeps_unsaved(line):
    """An explicit result for the same unsaved edit, not a rejection before refresh."""
    if "刷新" not in line or re.search(r"禁止|反例|假设|可能|如果|若|不再|不会|是否|[?？]", line):
        return False
    if re.search(r"输入(?:未保存的?|新)内容后(?:直接)?刷新(?:页面)?[，,]?(?:页面|文本框|输入框)?"
                 r"(?:仍|继续)?(?:显示|保留)(?:新输入|当前编辑|未保存)的?内容$", line):
        return True
    pair = re.search(r"已保存“([^”]{1,60})”[，,]输入“([^”]{1,60})”后(?:直接)?刷新(?:页面)?[，,]"
                     r"(?:文本框|输入框|页面)(?:仍)?显示“\2”$", line)
    return bool(pair and pair[1] != pair[2])


def _adds_reload(part):
    if re.search(r"不|禁止|无需|避免|取消|禁用|[？?]", part):
        return False
    return bool(re.search(
        r"(?:页面(?:自动刷新|执行刷新操作)(?=$|后|并)|系统(?:成功)?写入(?:成功)?并刷新页面"
        r"|(?:自动刷新|(?:直接|自动)?触发刷新)(?:当前|整个)?(?:页面|浏览器)"
        r"|(?:直接|自动)?触发(?:当前|整个)?(?:页面|浏览器)刷新"
        r"|(?:写入|保存|提交)成功(?:后系统|则)(?:提示[^，。；]{1,12}并)?刷新页面(?:显示|以|来))"
        r"(?!中的|内的|上的|数据|状态|列表)", part))


def implementation_conflict(content, users):
    """Check assertions only. Never execute a generated pattern or SQL string."""
    if not users:
        return None
    raw = raw_numeric_grammar(users)
    sqlite = sqlite_only(users)
    reload = separate_reload(users)
    saved = saved_on_reload(users)
    stored = unchanged_storage(users)
    upstream = "。".join(users.values()) if upstream_inputs(users) else ""
    if not (raw or sqlite or reload or saved or stored or upstream):
        return None
    texts = [content.get("supplemental_text"), content.get("background")]
    for section in ("goals", "acceptance_criteria", "confirmed_assumptions", "development_constraints",
                    "technical_constraints"):
        texts.extend(content.get(section) or ())
    for row in content.get("requirements", ()):
        texts.extend((row["text"], *row.get("acceptance_criteria", ())))
    for text in texts:
        if not isinstance(text, str):
            continue
        for line in re.split(r"[。；;\n]", text):
            if re.search(r"不支持|不兼容|禁止|错误示例|反例|不可用|不得|不应|不能|不可|不要|应避免|[?？]\s*$", line):
                continue
            if upstream and _adds_upstream_policy(line, upstream):
                return UPSTREAM_HINT
            if raw and _accepts_spaced_number(line):
                return RAW_INPUT_HINT
            if raw and any(re.search(r"^\^\(?(?:\\s|\[ \]| )[*+?]|(?:\\s|\[ \]| )\)?[*+?]\$", pattern)
                           for pattern in re.findall(r"\^[^$\n]{1,90}\$", line)
                           if r"\d" in pattern or "[0-9]" in pattern):
                return RAW_INPUT_HINT
            if sqlite:
                # “避免行锁” rejects the mechanism; “用行锁避免冲突” proposes it.
                for lock in re.finditer(r"\bFOR\s+UPDATE\b|行级锁|(?<![执进运并])行锁|按行加锁|行级写锁", line, re.I):
                    prefix = re.split("[，,]", line[:lock.start()])[-1]
                    if not re.search(
                            r"不(?:再|提供|用|具备|依赖|允许|需要|采用|使用|具有)|无需|避免|没有|未使用|放弃|移除|取消|而非|无$",
                            prefix):
                        return SQLITE_HINT
            if (stored and _EDIT_COMPARISON.search(line)
                    and re.search(r"(?:若|如果|当|仅当|原值未变|条件|否则|则|判定|时[，,]刷新)", line)
                    and not re.search(r"即使|无须|无需|不(?:要求|代表|等于|意味|依赖|以|需要)|无关|无论|即便|并非|而非|不是", line)):
                return STORED_VALUE_HINT
            if saved and _keeps_unsaved(line):
                return UNSAVED_HINT
            if reload and any(_adds_reload(part) for part in re.split(r"[，,]", line)):
                return RELOAD_HINT
            if raw and re.search(r"\^(?:-\?|\[-\]\?)?0[+*](?:\\d|\[0-9\])\{\d+,\d+\}\$", line):
                return "额外的零前缀改变了允许输入或总位数。用用户的位数和符号规则及验收例子描述，不另写正则"
    return None


def missing_explicit_rule(rows, users, *, supplement="", confirmed=()):
    """Catch loss of explicit input policies and unit rates. Leave ambiguity to independent review."""
    if not users:
        return None
    statements = [text for row in rows for text in (row["text"], *row.get("acceptance_criteria", ()))]
    # Questions, withdrawals and alternative rules need semantic review. A quoted or
    # superseded instruction must not silently become a new mandatory condition.
    original = "。".join("".join(text.split()) for text in users.values())
    clauses = [s for s in re.split(r"[。；;\n]", original)
               if not re.search(r"是否|改为|取消|撤销|不要|禁止|不再|不得|不应|不能|[?？]", s)]
    # A one-way condition does not specify the opposite branch. Only flag
    # an explicit reversed state and an asserted outcome, never a question.
    for subject in re.findall(r"(?:若|如果|当)([\u4e00-\u9fff]{2,8})未变[，,]", original):
        opposite = re.escape(subject) + r"(?:已变|已改变|发生变化)"
        if re.search(opposite + r"|反之|否则|改为|撤销|[?？]", original):
            continue
        if any(re.search(opposite + r"[^。；;？?]{0,45}(?:显示|保留|恢复|返回|清空)", line)
               and not re.search(r"禁止|不应|未约定|不定义|待确认|[?？]", line) for line in statements):
            return "条件只有一个方向。保留已说明的前提与结果，不得反推相反状态的验收行为"
    if separate_reload(users) and any(
            _adds_reload(part) for line in statements for part in re.split(r"[。；;，,\n]", line)):
        return RELOAD_HINT
    # A numeric grammar and a separate no-trim rule jointly exclude whitespace.
    # Free text, ambiguous grammars and changes to that policy need semantic review.
    if raw_numeric_grammar(users):
        if any(removes_spaces(text) or _accepts_spaced_number(text) for text in confirmed if isinstance(text, str)):
            return "confirmed_assumptions 不能把自动去除空格当成已确认要求。" + RAW_INPUT_HINT
        # Inspect only literal regex notation. Never run a model-supplied expression.
        for part in re.split(r"[。；;\n]", supplement if isinstance(supplement, str) else ""):
            if re.search(r"禁止|错误示例|反例|不得|不应|不能|不可|不要|应避免|[?？]\s*$", part):
                continue
            for pattern in re.findall(r"\^[^$\n]{1,90}\$", part):
                if (r"\d" in pattern or "[0-9]" in pattern) and re.search(
                        r"^\^(?:\\s|\[ \])[*+?]|(?:\\s|\[ \])[*+?]\$$", pattern):
                    return "supplemental_text 中的数字校验表达式允许空格，与用户的半角数字格式冲突"
        for row in rows:
            if any(_accepts_spaced_number(text) for text in (row["text"], *row.get("acceptance_criteria", ()))):
                return f"{row['id']} 含空格示例和数字格式相冲突。" + RAW_INPUT_HINT
            if not re.search(r"整数|半角数字|数字输入", row["text"]):
                continue
            for line in (row["text"], *row.get("acceptance_criteria", ())):
                if removes_spaces(line) or any(_SPACES.search(part) and not re.search(r"不|禁|无效|拒绝|[?？]", part)
                       for part in re.split(r"[，,。；;]", line)):
                    return f"{row['id']} 输入格式与原文冲突。" + RAW_INPUT_HINT
    # Match an explicit extra-field policy in either word order. A different field or
    # an unrelated "ignore" in another sentence is not evidence.
    extras = r"(?:其他|其它|多余|额外|未定义|未知)(?:的)?字段"
    ignore = re.compile(rf"(?<!不)(?<!禁止)忽略{extras}|{extras}(?:(?:均|一律|将|会)?(?:被)?忽略|时[，,]忽略这些字段)")
    if (any(ignore.search(s) for s in clauses) and not any(ignore.search("".join(line.split()))
            and not re.search(r"不(?:要|得|再|能|应)?忽略|禁止忽略", line) for line in statements)):
        return "requirements 缺少用户明确的额外字段处理规则，请保留输入策略和验收"
    rate = re.compile(r"首([\u4e00-\u9fff]{1,5})(\d+(?:\.\d+)?)元[,，]每(?:多|增加)?(\d+)\1(?:加|增加|另加)(\d+(?:\.\d+)?)元")
    rates = {r for clause in clauses for r in rate.findall(clause)}
    if len(rates) == 1:
        values = {"".join(line.split()) for line in statements}
        if not any(rates.intersection(rate.findall(line)) for line in values):
            return "requirements 缺少原始计价规则。按用户原文保留起价、每次增量和单价，示例不能替代规则"
    return None


def candidate_scope_problem(content, parent=None, *, same_input=False, users=None, roots=None, withdrawals=(), authorized_changes=None):
    """A non-empty message is not itself authorization to enlarge the scope."""
    prior = {r["id"]: r for r in (parent or {}).get("requirements", ())}
    from .review_validation import _successors
    rows = content.get("requirements", ())
    if not isinstance(rows, (tuple, list)) or any(
        not isinstance(r, Mapping) or not isinstance(r.get("id"), str) or not isinstance(r.get("text"), str)
        or not isinstance(r.get("acceptance_criteria", ()), (tuple, list))
        or any(not isinstance(line, str) for line in r.get("acceptance_criteria", ()))
        for r in rows
    ):
        return "候选需求或验收条件格式无效"
    current = {r["id"]: r for r in rows}
    if len(rows) != len(current):
        return "需求 ID 重复"
    detached = _detached_condition(rows) if not prior else None
    if not withdrawals and not authorized_changes and (problem := (
            implementation_conflict(content, users) or missing_explicit_rule(
                rows, users, supplement=content.get("supplemental_text"),
                confirmed=content.get("confirmed_assumptions") or ()))):
        return f"{problem.rstrip('。')}。{detached}" if detached else problem
    if detached:
        return detached
    changes = content.get("requirement_changes") or ()
    if not isinstance(changes, (list, tuple)) or any(not isinstance(r, Mapping) for r in changes):
        return "需求变更记录格式无效"
    replacements = set()
    for old in prior.keys() - current.keys():
        ids = _successors(old, prior, current, changes)
        if not ids and any(isinstance(row, Mapping) and row.get("previous_id") == old
                           and row.get("replacement_ids") for row in changes):
            return f"{old} 后继需求必须保留关联的原始证据、类型和模块，不能循环或指向无关对象"
        if not ids and old not in withdrawals and not _withdrawn(old, users):
            return f"{old} 缺少用户明确删除的依据，请保留原条目或标记合并去向"
        replacements.update(ids)
    seen = {}
    for item in content.get("requirements", ()):
        rid, text = item["id"], _text(item["text"])
        old = prior.get(rid)
        key = re.sub(r"\s+", "", text)
        if key in seen:
            return f"{rid} 与 {seen[key]} 正文重复，请合并为一条，汇总验收、来源及模块，保留旧 ID 去向"
        seen[key] = rid
        previous_text = _text(old["text"]) if old else ""
        new_criteria = set(item.get("acceptance_criteria", ())) - set((old or {}).get("acceptance_criteria", ()))
        unchanged = old and text == previous_text and old.get("priority") == item.get("priority")
        if unchanged and not new_criteria and set(old.get("source_seqs", ())) == set(item.get("source_seqs", ())):
            continue
        if not old and same_input and prior and rid not in replacements:
            return f"{rid} 缺少范围变更，退修请在原 ID 补充条件或验收，拆分需明确来源与去向"
        statements = [*sorted(new_criteria)]
        if not unchanged:
            statements.insert(0, text)
        if any(re.search(r"^(?:待验证|待确认|未确认|候选方案|备选方案|暂定方案)\s*[:：]|^若.+(?:被推翻|未通过验证)",
                         _text(line)) for line in statements):
            return f"{rid} 是未决方案，请移至 assumptions 或 alternatives，仅在需求中保留已确认行为"
        if not users:
            continue
        sources = item.get("source_seqs", ())
        user_ids = {k for seq in sources for k in (roots or {}).get(seq, (seq,)) if k in users}
        if not user_ids:
            return f"{rid} 缺少用户目标依据，请引用原始需求消息或并回已有需求"
        clauses = [s for k in user_ids for s in re.split(r"[，。；;、\n]", users[k])
                   if not re.search(r"不(?:需要|支持|允许|提供|做|要)|[不无](?:增加|新增|开通)|无需|禁止|暂不|排除|沿用讨论中|先采用最小", s)]
        if approved := (authorized_changes or {}).get(rid):
            clauses.extend(s for s in re.split(r"[，。；;、\n]", approved)
                           if not re.search(r"不(?:需要|支持|允许|提供|做|要)|无需|禁止|暂不|排除", s))
        evidence = [users[k] for k in user_ids]
        if approved:
            evidence.append(approved)
        if _strengthens_optional(evidence, statements):
            return f"{rid} 将用户不要求的事项写成了强制或禁止条款。保留可选语义，具体实现取舍移至方案说明"
        anchors = _topics(" ".join(clauses))
        # Do not mistake an observable outcome in an acceptance test for an additional feature.
        for line in statements:
            for capability in _capabilities(line):
                words = _topics(capability)
                if words and not words.intersection(anchors):
                    location = ("text" if line == text else
                                f"acceptance_criteria/{item['acceptance_criteria'].index(line)}")
                    return (f"{rid}/{location} 的新增能力在所引用户原话中没有对应对象。"
                            "核对引用，移除无依据的新增功能，保留原目标与整改要求的可观察结果")
    return None


def user_roots(messages):
    """Follow only backwards edges within this visible, non-superseded snapshot."""
    result = {}
    for message in sorted(messages, key=lambda m: m.seq):
        if getattr(message.role, "value", message.role) == "user":
            result[message.seq] = {message.seq}
        else:
            result[message.seq] = {i for seq in message.source_seqs if seq < message.seq
                                   for i in result.get(seq, ())}
    return result
