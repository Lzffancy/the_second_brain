"""个人域词表（9 个域 + 意图轴 + 理论白名单）。

词表是被标注与评估的唯一口径来源；改这里即改 vocab_ver，需要重跑 tag。
"""

# 9 个个人域：id 固定，展示名可改
DOMAINS: list[dict] = [
    {
        "id": "self",
        "name": "我的底色",
        "desc": "稳定的我：性格、气质、天赋、身份认同、他人如何看待我、潜意识与梦境里反复出现的自我形象",
        "boundary": "讲稳定的'我是谁'归这里；讲此刻的情绪/疲惫归 state。",
    },
    {
        "id": "belief",
        "name": "我的信条",
        "desc": "我相信什么：价值观、意义感、哲学、宗教、玄学命理、人生取向与底线",
        "boundary": "抽象的原则与信念归这里；具体做某个决定的过程归 direction。",
    },
    {
        "id": "growth",
        "name": "我的成长",
        "desc": "我怎么学、怎么变强：技能、知识、学习方法、认知框架、复盘与方法论",
        "boundary": "学到什么/怎么学归这里；职业路径与去留选择归 direction，正在干的工作归 career。",
    },
    {
        "id": "direction",
        "name": "我的方向",
        "desc": "我要去哪：成长方向、职业发展路径、目标设定、重大选择与权衡、阶段性复盘",
        "boundary": "面向未来的选择与规划归这里；日常执行中的具体任务归 career。",
    },
    {
        "id": "passion",
        "name": "我的热爱",
        "desc": "我喜欢什么、怎么过日子：兴趣爱好、休闲娱乐、旅行户外、生活方式、生活小技巧与窍门",
        "boundary": "为兴趣/体验做的事归这里；为工作做的项目归 career。",
    },
    {
        "id": "relation",
        "name": "我的关系",
        "desc": "我和谁：亲密关系、择偶婚恋、家庭、朋友、社交互动与沟通模式",
        "boundary": "涉及具体他人及关系动力归这里；只讲自己的内在情绪归 state。",
    },
    {
        "id": "state",
        "name": "我的状态",
        "desc": "此刻的我：健康体检、睡眠、运动、饮食、用药、精力、情绪与压力反应",
        "boundary": "即时/阶段性的身心状况归这里；长期性格特质归 self。",
    },
    {
        "id": "career",
        "name": "我的事业",
        "desc": "我靠什么立足：工作项目、职场处境、绩效与协作、行业判断、商业方案与专业事务",
        "boundary": "正在做的工作与职业处境归这里；去哪/要不要转归 direction。",
    },
    {
        "id": "money",
        "name": "我的钱",
        "desc": "我怎么花钱、怎么看待风险：消费与选购、理财投资、社保养老、大额支出与财务决策",
        "boundary": "谈钱与资源分配归这里；纯产品评测也归这里（消费决策）。",
    },
]

INTENTS = ["决策", "方法", "事实", "情绪", "创作"]

# 结论层理论白名单：结论卡的 theory_ref 只能取这里的 id
THEORIES: list[dict] = [
    {"id": "ryff_pwb", "name": "Ryff 心理幸福感六维", "ref": "Ryff (1989)"},
    {"id": "sdt", "name": "自我决定论基本需要", "ref": "Deci & Ryan (2000)"},
    {"id": "schwartz_values", "name": "施瓦茨基本价值观", "ref": "Schwartz (1992)"},
    {"id": "prospect_theory", "name": "前景理论", "ref": "Kahneman & Tversky (1979)"},
    {"id": "money_scripts", "name": "财富脚本", "ref": "Klontz et al. (2011)"},
    {"id": "attachment", "name": "依恋理论", "ref": "Bowlby (1969); Hazan & Shaver (1987)"},
    {"id": "narrative_identity", "name": "叙事身份", "ref": "McAdams & McLean (2013)"},
    {"id": "possible_selves", "name": "可能自我", "ref": "Markus & Nurius (1986)"},
    {"id": "personal_projects", "name": "个人项目分析", "ref": "Little (1983)"},
    {"id": "personal_informatics", "name": "个人自追踪 / 反思", "ref": "Li et al. (2010); Epstein et al. (2015)"},
    {"id": "super_life_career", "name": "生涯彩虹 / 生活空间", "ref": "Super (1980)"},
    {"id": "holland_riasec", "name": "职业兴趣 RIASEC", "ref": "Holland (1997)"},
    {"id": "big_five", "name": "大五人格", "ref": "Costa & McCrae (1992)"},
    {"id": "via_strengths", "name": "VIA 性格优势", "ref": "Peterson & Seligman (2004)"},
]

DOMAIN_IDS = [d["id"] for d in DOMAINS]
DOMAIN_BY_ID = {d["id"]: d for d in DOMAINS}
THEORY_IDS = [t["id"] for t in THEORIES]


def vocab_version() -> str:
    import hashlib
    import json

    raw = json.dumps({"domains": DOMAINS, "intents": INTENTS}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def vocab_prompt() -> str:
    """给判定 prompt 用的词表文本。"""
    lines = []
    for d in DOMAINS:
        lines.append(f"- {d['id']} = {d['name']}：{d['desc']}（边界：{d['boundary']}）")
    return "\n".join(lines)
