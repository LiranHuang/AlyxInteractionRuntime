from __future__ import annotations

import os
import re
from typing import Any

from qqa_plugin_sdk import PluginServices


MASTER_HELP_SECRET = '534612161'
BRIEF_HELP = (
    '📌【Alyx 基础指令】\n'
    '🎯 WOTB：绑定账号、我的战绩、查战绩、查军团、对比战绩\n'
    '🎮 日常：鹿管签到、牛牛决斗、口袋帕佬、铁血农场、最后据点\n'
    '💎 资产：我的资产、功勋账单、猫猫士多店、铁血军火库\n'
    '📚 群功能：组队匹配、群等级、用户画像/好感度、联网查询\n'
    '🛠️ 管理：军团周报、入群审核/改名片、军团经济、干部权限\n'
    '🔎 更多：help 展开\n'
    '🧭 专题：help WOTB账号 / 鹿管签到 / 牛牛决斗 / 口袋帕佬 / 铁血农场 / 末日 / 军团功勋 / 组队匹配 / 群等级 / 用户画像与好感度 / 军团周报 / 入群审核 / 管理'
)


def _normalize_help_command_text(content: str, services: PluginServices | None = None) -> str:
    text = str(content or '').strip()
    text = text.replace('@Alyx', '').replace('@alyx', '').strip()
    if services is not None:
        try:
            self_ids = services.framework_bridge().self_user_ids()
        except RuntimeError:
            self_ids = set()
        for self_id in self_ids:
            text = re.sub(r'@' + re.escape(self_id) + r'(?!\d)', '', text)
    return text.strip()


def _basic_help_reply(expanded: bool) -> str:
    if not expanded:
        return (
            '📌【Alyx 基础指令】\n\n'
            '🎯 WOTB 战绩\n'
            '├ 绑定WOTB账号 <昵称> / 解除绑定\n'
            '├ 我的战绩 / 查战绩 <昵称>\n'
            '└ 查军团 <军团名> / 对比战绩 A 和 B\n\n'
            '🎮 游戏与日常\n'
            '├ 鹿 / 看鹿 / 鹿榜 / 补鹿 15\n'
            '├ 我的牛牛 / 牛牛决斗 @用户 / 牛牛榜\n'
            '├ 我的帕佬 / 捕捉 @用户 帕佬球 / 出战 @帕佬用户 / 帕佬对决 @训练师 / 挑战道馆\n'
            '├ 我的农场 / 种田 / 收获 / 钓鱼\n'
            '└ 末日 / 探索 <区域> / 建设 <设施>\n\n'
            '💎 资产与军团服务\n'
            '├ 我的资产 / 功勋账单\n'
            '├ 猫猫士多店 / 铁血军火库\n'
            '└ 有人组队吗 / 我来 / 取消组队\n\n'
            '📚 资料与成长\n'
            '├ 我的群等级 / 我的画像 / 我的好感度\n'
            '├ 军团周报 / 入群审核 / 群名片整改（干部）\n'
            '└ 天气、新闻、路线等联网查询\n\n'
            '🔎 展开：help 展开\n'
            '🧭 专题：help WOTB账号 / 鹿管签到 / 牛牛决斗 / 口袋帕佬 / 铁血农场 / 末日 / 军团功勋 / 组队匹配 / 群等级 / 用户画像与好感度 / 军团周报 / 入群审核 / 管理'
        )[:1400]
    return (
        '📌【基础指令（展开）】\n\n'
        '1️⃣ 帮助入口\n'
        '├ help / 帮助 / 指令 / 功能 / 菜单\n'
        '├ help WOTB账号 / 鹿管签到 / 牛牛决斗 / 口袋帕佬 / 铁血农场 / 末日\n'
        '├ help 军团功勋 / 组队匹配 / 群等级 / 用户画像与好感度\n'
        '└ help 副团长 / help 团长 / help master <密钥>\n\n'
        '2️⃣ WOTB 战绩与军团查询\n'
        '├ 绑定账号 <昵称> / 解除绑定 / 解绑账号\n'
        '├ 我的战绩 / 查战绩 <昵称> / 查询 <昵称>\n'
        '├ 详细战绩 / 近况 / 刷新我的战绩\n'
        '├ 对比战绩 玩家A 和 玩家B / 对比我和 @用户\n'
        '└ 我的军团 / 查军团 <军团名> / 查军团成员 <军团名>\n\n'
        '3️⃣ 游戏与日常\n'
        '├ 鹿 / 看鹿 / 鹿榜 / 补鹿 / 鹿锁\n'
        '├ 我的牛牛 / 牛牛决斗 @用户 / 牛牛商店 / 牛牛通缉 @用户\n'
        '├ 我的帕佬 / 捕捉 @用户 帕佬球 / 出战 @帕佬用户 / 帕佬商店 / 帕佬对决 @训练师 / 挑战道馆\n'
        '├ 我的农场 / 种田 / 收获 / 钓鱼 / 农场加工 / 农场专精\n'
        '└ 末日 / 基地 / 探索 <区域> / 基地仓库 / 结盟 @用户\n\n'
        '4️⃣ 资产与功勋\n'
        '├ 我的资产 / 我的仓库 / 功勋账单 / 资产流水\n'
        '├ 猫猫士多店 / 购买 <名称> [数量]\n'
        '└ 铁血军火库 / 我的订单 / 查看订单 <订单号>\n\n'
        '5️⃣ 群互动与管理\n'
        '├ 有人组队吗 / 我来 / 取消匹配\n'
        '├ 我的群等级 / 我的画像 / 我的好感度 / 回忆册\n'
        '├ 军团周报 / 入群审核 / 群名片整改 / 军团经济\n'
        '└ 天气 / 新闻 / 路线 / 火车 / 电影等联网查询'
    )[:1400]


def _leader_help_reply(expanded: bool) -> str:
    if not expanded:
        return (
            '🛡️【团长权限】\n\n'
            '📊 周报与群务\n'
            '├ 生成本周汇报\n'
            '├ 执行群名片整改 / 回滚上次群名片整改\n'
            '└ 清空组队匹配状态 / 重置本周@全体统计\n\n'
            '⚙️ 运行设置\n'
            '├ 设置随机回复概率\n'
            '├ 解除 @用户 绑定\n'
            '└ 查看军团经济 / 军团基金流水\n\n'
            '🔎 更多：help 团长 展开'
        )[:1400]
    return (
        '🛡️【团长权限（展开）】\n\n'
        '1️⃣ 周报管理\n'
        '├ 生成本周汇报 / 自动生成本周汇报\n'
        '├ 查看本周汇报状态\n'
        '└ 修正本周 <分团> 进度 <x/10>\n\n'
        '2️⃣ 群名片管理\n'
        '├ 检查群名片格式 / 预览群名片整改\n'
        '├ 执行群名片整改 / 标记不规范群名片\n'
        '└ 回滚上次群名片整改\n\n'
        '3️⃣ 组队与随机回复\n'
        '├ 查看组队匹配状态 / 清空组队匹配状态\n'
        '├ 查看随机回复设置 / 开启随机回复 / 关闭随机回复\n'
        '└ 设置随机回复概率 3% / 清空随机回复冷却\n\n'
        '4️⃣ @全体统计\n'
        '├ 查看本周@全体统计 / 查看@全体次数\n'
        '└ @全体统计 / 重置本周@全体统计\n\n'
        '5️⃣ WOTB 成员管理\n'
        '├ 查看已绑定WOTB成员 / 查看WOTB未活跃成员\n'
        '├ 查看最近军团变动 / 生成WOTB成员摘要\n'
        '└ 强制刷新WOTB资料 <user_id> / 删除WOTB绑定 <user_id> / 解除 @用户 绑定\n\n'
        '6️⃣ 军团经济与订单\n'
        '├ 查看军团经济 / 军团经济 / 查看军团基金 / 军团基金\n'
        '├ 查看分团账户 / 分团账户 / 军团基金流水 / 军团基金收支\n'
        '├ 查看功勋排行榜 / 扣除功勋 @用户 <数量> 原因 <原因>\n'
        '└ 查看军火库订单 / 完成订单 <订单号> / 退款订单 <订单号>\n\n'
        '7️⃣ 上下文\n'
        '└ 重置本群上下文'
    )[:1400]


def _deputy_help_reply(expanded: bool) -> str:
    if not expanded:
        return (
            '🧭【副团长权限】\n\n'
            '📊 周报协作\n'
            '├ 查看本周汇报状态\n'
            '└ A团 + 截图 上传进度\n\n'
            '🪪 成员与群务\n'
            '├ 检查群名片格式\n'
            '├ 查看已绑定WOTB成员 / 查看WOTB未活跃成员\n'
            '└ 查看最近军团变动\n\n'
            '🎯 协同查看\n'
            '├ 查看组队匹配状态\n'
            '└ 查看本周@全体统计\n\n'
            '🔎 更多：help 副团长 展开\n'
            '⚠️ 生成最终周报仅限团长及以上。'
        )[:1400]
    return (
        '🧭【副团长权限（展开）】\n\n'
        '1️⃣ 周报相关\n'
        '├ 查看本周汇报状态\n'
        '├ A团 + 截图 / B团 + 截图 / HHC总部 + 截图\n'
        '└ A团进度 + 截图 / A团汇报 + 截图\n\n'
        '2️⃣ 群名片预览\n'
        '├ 检查群名片格式\n'
        '└ 预览群名片整改\n\n'
        '3️⃣ WOTB 查询\n'
        '├ 查看已绑定WOTB成员 / 查看WOTB未活跃成员\n'
        '└ 查看最近军团变动 / 生成WOTB成员摘要\n\n'
        '4️⃣ 组队与@全体\n'
        '├ 查看组队匹配状态 / 取消组队匹配\n'
        '└ 查看本周@全体统计 / 查看@全体次数 / @全体统计\n\n'
        '5️⃣ 群等级\n'
        '└ 查本群等级排行 / 群等级额度\n\n'
        '⚠️ 副团长可以查看和汇报，但不能生成最终周报。'
    )[:1400]


def _master_help_reply(expanded: bool) -> str:
    if not expanded:
        return (
            '🧩【Master 维护权限】\n\n'
            '🗂️ 资料与上下文\n'
            '├ 重建资料索引\n'
            '├ 重置本群上下文\n'
            '└ 重置我的私聊上下文\n\n'
            '🛠️ 服务与画像\n'
            '├ 查看系统状态\n'
            '├ 用户画像 / 好感度维护\n'
            '└ 查看高级维护命令\n\n'
            '🔎 更多：help master <密钥> 展开'
        )[:1400]
    return (
        '🧩【Master 维护权限（展开）】\n\n'
        '1️⃣ 资料维护\n'
        '└ 重建资料索引\n\n'
        '2️⃣ 上下文\n'
        '├ 重置本群上下文\n'
        '└ 重置我的私聊上下文\n\n'
        '3️⃣ 服务维护\n'
        '├ 查看服务状态 / 查看 worker 状态\n'
        '├ 查看最近错误 / 查看功能开关\n'
        '└ 查看群注册表\n\n'
        '4️⃣ 角色维护\n'
        '├ 授权团长 @用户 / 授权副团长 @用户\n'
        '└ 撤销团长 @用户 / 撤销副团长 @用户\n\n'
        '5️⃣ 用户画像 / 好感度维护\n'
        '├ 查看 @用户 画像 / 查看 @用户 好感度\n'
        '├ 调整 @用户 好感度 +N 原因 ...\n'
        '└ 重置 @用户 好感度\n\n'
        '🔒 不显示密钥/token/敏感路径。'
    )[:1400]


TOPIC_HELP_ALIASES = {
    'wotb': {'wotb', 'wotb账号', '战绩', '坦闪', '闪击战', '军团查询'},
    'deer': {'鹿', '鹿管', '鹿管签到', '鹿签到'},
    'niuniu': {'牛牛', '牛牛决斗', '牛子', '牛子决斗'},
    'palou': {'口袋帕佬', '帕佬', '帕佬对决', '帕佬商店'},
    'farm': {'铁血农场', '农场'},
    'zombie': {'末日', '最后据点', '基地', '末日基地'},
    'merit': {'军团功勋', '功勋', '资产', '军火库', '我的资产'},
    'team': {'组队', '组队匹配', '匹配'},
    'level': {'群等级', '群等级额度', '额度'},
    'profile': {'用户画像', '用户画像与好感度', '画像', '好感度'},
    'weekly': {'军团周报', '周报', '本周汇报'},
    'join': {'入群审核', '改名片', '自动改名片', '群名片'},
    'web': {'联网查询', '知识查询', '联网', '搜索'},
    'admin': {'管理', '管理工具', '干部', '权限'},
}


def _topic_help_reply(topic: str, expanded: bool, services: PluginServices) -> str:
    if topic == 'palou':
        try:
            text = services.plugin_service('pocket_palou').help_text()
        except Exception:
            text = ''
        return text if isinstance(text, str) and text.strip() else '口袋帕佬插件当前不可用喵。'

    replies = {
        'wotb': (
            '🎯【WOTB / 战绩 / 军团】\n'
            '🪪 账号绑定\n'
            '├ 绑定WOTB账号/绑定坦闪账号/绑定闪击战账号/绑定账号 <昵称>\n'
            '├ 多候选：绑定第1个 / 绑定 ASIA\n'
            '└ 解绑WOTB账号/解绑坦闪账号/解绑闪击战账号/解绑账号（需团长确认解绑）\n\n'
            '📈 战绩查询\n'
            '├ 我的战绩 / 我的WOTB / 我的坦闪 / 我的账号 / 查看我的战绩 / 查看我的账号\n'
            '├ 详细战绩 / 近况 / 近30天战绩 / 近60天战绩 / 近90天战绩\n'
            '└ 查战绩/查询战绩/查WOTB/查坦闪/查闪击战/查玩家/查询 <昵称或ID> [服务器] / 查战绩 @用户\n\n'
            '🏷️ 军团与对比\n'
            '├ 我的军团 / 查看我的军团 / 查军团/查询军团/查战队/查clan/查军团成员 <军团名>\n'
            '├ 对比战绩 玩家A 和 玩家B / 比较战绩 玩家A 和 玩家B / 对比我和 玩家或@用户\n'
            '└ 刷新我的战绩 / 刷新战绩 <昵称> / 强制刷新战绩 <昵称> / 刷新军团 <军团名>'
        ),
        'deer': (
            '🦌【鹿管签到】\n'
            '✅ 签到\n'
            '├ 🦌 / 鹿 / 鹿管：今日签到\n'
            '└ 鹿 @用户 / 🦌 @用户 / 帮鹿 @用户 / 帮🦌 @用户：帮别人签到\n\n'
            '📅 查看\n'
            '├ 看鹿 / 看🦌 / 看看日历 / 查看日历 / 看鹿 @用户\n'
            '├ 鹿榜 / 🦌榜 / 鹿管排行榜：总次数榜\n'
            '└ 本月鹿榜 / 本月🦌榜 / 本月鹿管排行榜：本月榜\n\n'
            '🧷 补签与锁定\n'
            '├ 补鹿 15 / 补🦌 15\n'
            '├ 戒鹿 15 / 戒🦌 15 / 寸止 15（寸止不填默认今天）\n'
            '└ 鹿锁 / 锁鹿 / 鹿管上锁；鹿解锁 / 解锁鹿 / 鹿管解锁\n\n'
            '🔎 鹿帮助 / 鹿管帮助 / 🦌帮助\n'
            '说明：已开启牛牛的群会同步触发牛牛锻炼和每日道具。'
        ),
        'niuniu': (
            '⚔️【牛牛决斗】\n'
            '📍 状态\n'
            '├ 我的牛牛 / 牛牛 / 查看牛牛：长度、称号、战绩\n'
            '└ 牛牛战绩 / 牛牛记录 / 牛牛战报 / 牛牛历史\n\n'
            '🥊 对战\n'
            '├ 牛牛决斗 @用户 / 牛子决斗 @用户 / 决斗 @用户\n'
            '└ 牛牛通缉 @用户 / 牛牛贴贴 @用户 / 牛牛合体 @用户\n\n'
            '🎒 道具\n'
            '├ 牛牛道具 / 牛子道具：查看道具和下次决斗装备\n'
            '├ 使用道具 伟哥/护裆/偷牛卡/锁长卡/反转卡 / 使用护裆\n'
            '└ 牛牛商店 / 牛子商店 / 购买 <道具> / 购买护裆\n\n'
            '🏆 排行与帮助\n'
            '├ 牛牛榜 / 牛牛排行 / 牛牛月榜 / 牛牛赛季 / 牛牛冠军 / 牛牛周榜\n'
            '└ 重开牛牛 / 重置牛牛 / 牛牛重开 / 牛牛帮助 / 牛牛决斗帮助 / 牛牛菜单'
        ),
        'farm': (
            '🌾【铁血农场】\n'
            '🏡 查看\n'
            '├ 铁血农场 / 我的农场 / 农场 / 他的农场 @用户 / 农场电视\n'
            '└ 农场图鉴 / 农场排行 / 农场帮助 / help 铁血农场 展开\n\n'
            '🌱 生产\n'
            '├ 种田/种植 <作物> [数量] / 施肥 / 浇水 / 收获 / 偷菜 @用户 / 钓鱼\n'
            '├ 农场加工 / 加工 <成品名>\n'
            '└ 农场专精 / 选择专精 <种植户/渔夫/后勤官/工匠>\n\n'
            '🛒 建设与道具\n'
            '├ 农场商店 / 农场家具 / 购买 <名称> / 使用 <道具名> / 使用道具 <道具名>\n'
            '└ 购买农田 / 农场建筑 / 升级建筑 <名称> / 农场小屋\n\n'
            '📦 订单与经济\n'
            '├ 农场订单 / 今日订单 / 农场委托 / 农场灾害 / 购买保险\n'
            '├ 军团后勤订单 / 后勤提交 <物品名> <数量|全部>\n'
            '└ 出售收成 / 出售 <物品名> [数量] / 农场币充值 <功勋数> / 农场币提现 <功勋数>'
        ),
        'zombie': (
            '🧟【最后据点 / 末日基地】\n'
            '🏚️ 基地\n'
            '├ 基地 / 我的基地 / 末日 / 最后据点：查看基地状态\n'
            '├ 建设 <设施> / 升级 <设施>\n'
            '└ 基地仓库 / 末日仓库 / 基地资源 / 幸存者 / 基地幸存者 / 资源点 / 资源池\n\n'
            '🧭 行动\n'
            '├ 探索 <区域> / 搜刮 <区域>：超市、医院、警局、工地、居民区、地铁站\n'
            '└ 救援 / 清剿\n\n'
            '🤝 联盟\n'
            '├ 结盟 @用户 / 解除结盟 @用户 / 取消结盟 @用户 / 我的盟友 / 盟友\n'
            '└ 末日帮助 / 基地帮助 / 最后据点帮助 / help 末日 展开\n\n'
            '说明：最后据点和铁血农场完全隔离。'
        ),
        'merit': (
            '💎【我的资产 / 功勋 / 军火库】\n'
            '🎒 个人资产\n'
            '├ 我的资产 / 查看我的资产 / 我的仓库 / 我的功勋\n'
            '└ 功勋账单 / 我的功勋流水\n\n'
            '☕️ 商店与订单\n'
            '├ 铁血军火库 / 军火库 / 查看商品\n'
            '├ 猫猫士多店 / 购买 <名称> [数量]：购买猫娘道具到“我的资产”\n'
            '└ 我的订单 / 查看我的订单 / 查看订单 <订单号> / 取消订单 <订单号>\n\n'
            '🛡️ 团长/订单管理\n'
            '├ 查看军团基金 / 查看分团账户 / 查看军团经济 / 军团基金流水\n'
            '├ 查看功勋排行榜 / 扣除功勋 @用户 <数量> 原因 <原因>\n'
            '└ 查看军火库订单 / 完成订单 <订单号> / 退款订单 <订单号>\n\n'
            '说明：非农场道具统一用“购买 <名称> [数量]”进入“我的资产”。'
        ),
        'team': (
            '🤝【组队匹配】\n'
            '├ 发起：有人组队吗 / 有人组队嘛 / 有没有组队 / 我要组队 / 组队 / 求组队 / 双排 / 三排 / 开黑\n'
            '├ 补充：排位模式 10级 / 评级 8级\n'
            '├ 加入：我来 / 我也组 / +1 / 带我 / 加我 / 邀我 / 拉我\n'
            '├ 取消：取消匹配 / 取消组队 / 停止匹配 / 不找了\n'
            '└ 查看：查看组队匹配状态'
        ),
        'level': (
            '📊【群等级 / 每日额度】\n'
            '├ 我的群等级 / 查我的群等级\n'
            '├ 查群等级 @用户 / 查群等级 <QQ号>\n'
            '├ 查本群等级排行\n'
            '└ 群等级额度 / 每日对话次数规则\n\n'
            '说明：master 不限额度；团长/副团长无免费额度，群聊当天第 1、6、11… 次 Alyx/QQMA 对话各自动扣除 1 功勋。'
        ),
        'profile': (
            '💗【用户画像与好感度】\n'
            '├ 我的画像 / 查看我的画像\n'
            '├ 清除我的画像\n'
            '└ 我的好感度 / 查看我的好感度\n\n'
            '说明：查看或清理 Alyx 侧画像/关系信息，不暴露内部提示或隐藏实现。'
        ),
        'weekly': (
            '🗞️【HHC 军团周报】\n'
            '📥 收集\n'
            '├ 分团群直接发送军团任务截图：自动 OCR 收集\n'
            '└ 明确提交：本周汇报 / 本周进度 / 汇报 + 截图\n\n'
            '🧾 修正与查看\n'
            '├ 修正本周 <分团> 最高贡献 <玩家名> / 修正本周 <分团> 进度 <x/10>\n'
            '└ 查看本周汇报状态\n\n'
            '🛡️ 团长操作\n'
            '├ 生成本周汇报 / 生成周报（团长及以上）\n'
            '└ 转发周报到主群\n\n'
            '默认截止：每周三 12:00（北京时间）。\n'
            '经济口径：周报生产先进分团账户；分团账户优先承担本分团干部工资（团长5/周、副团长3/周）和税务。'
        ),
        'join': (
            '🪪【入群审核 / 自动改名片】\n'
            '├ 入群申请自动校验游戏ID、意向分团和 WOTB 昵称；低置信度转人工\n'
            '├ 加群后自动设置名片：x团+【个性名】+游戏昵称\n'
            '├ 查看加群审核记录 / 查看待设置名片 / 清理过期加群记录\n'
            '└ 检查群名片格式 / 预览群名片整改 / 执行群名片整改 / 回滚上次群名片整改\n\n'
            '示例名片：x团+【个性名】+游戏昵称。'
        ),
        'web': (
            '🌐【联网 / 知识查询】\n'
            '├ 可直接问：天气、新闻、路线、火车、电影、资料、事件、梗源等\n'
            '├ Alyx 功能/玩法问题优先看 help 专题；群内近期事件优先查群记忆\n'
            '└ 不确定会说明不确定，不编造；不会暴露系统路径、端口、token。'
        ),
        'admin': (
            '🛡️【干部/管理入口】\n'
            '├ 干部列表 / 干部天团：查看 master、团长、副团长\n'
            '├ help 副团长：周报查看/截图提交、名片预览、WOTB成员查询、组队/@全体统计\n'
            '├ help 团长：周报生成、名片整改、军团经济、订单\n'
            '└ help master <密钥>：查看 Master 维护指令\n\n'
            '权限列表已干净化：只保留 master、团长、副团长。'
        ),
    }
    return str(replies.get(topic) or '')[:1400]


def _master_help_key(services: PluginServices) -> str:
    from_env = str(os.environ.get('QQAGENT_MASTER_HELP_KEY', '') or '').strip()
    if from_env:
        return from_env
    cfg = services.framework_bridge().runtime_config()
    return str(cfg.get('master_help_key', MASTER_HELP_SECRET) or MASTER_HELP_SECRET).strip()


def parse_help_command(content: str, *, services: PluginServices | None = None) -> dict[str, Any]:
    text = _normalize_help_command_text(content, services)
    expanded = '展开' in text
    compact = re.sub(r'\s+', ' ', text).strip()
    if compact in {'help', '帮助', '指令', '功能', '菜单', 'alyx帮助', 'Alyx帮助'} or compact in {'help 展开', '帮助 展开'}:
        return {'is_help': True, 'topic': 'basic', 'expanded': expanded, 'provided_key': ''}
    if compact in {'help 副团长', '副团长帮助', '帮助 副团长', 'help deputy', 'help 副团长 展开', '副团长帮助 展开', 'help deputy 展开'}:
        return {'is_help': True, 'topic': 'deputy', 'expanded': expanded, 'provided_key': ''}
    if compact in {'help 团长', '团长帮助', '帮助 团长', 'help leader', 'help 团长 展开', '团长帮助 展开', 'help leader 展开'}:
        return {'is_help': True, 'topic': 'leader', 'expanded': expanded, 'provided_key': ''}
    if compact in {'help admin', '-help admin', 'help 管理员', '管理员帮助', '-help 管理员', 'help master口令', '-help master口令'}:
        return {'is_help': True, 'topic': 'deprecated_admin', 'expanded': expanded, 'provided_key': ''}
    topic_match = re.match(r'^(?:help|帮助)\s+(.+?)(?:\s+展开)?$', compact, flags=re.I)
    if topic_match:
        raw_topic = str(topic_match.group(1) or '').strip()
        if raw_topic.lower() not in {'master'}:
            for topic_key, aliases in TOPIC_HELP_ALIASES.items():
                if raw_topic in aliases or raw_topic.lower() in {str(x).lower() for x in aliases}:
                    return {'is_help': True, 'topic': topic_key, 'expanded': expanded, 'provided_key': ''}
    if compact in {'help master', '帮助 master', 'master 帮助'}:
        return {'is_help': True, 'topic': 'master', 'expanded': expanded, 'provided_key': ''}
    m = re.match(r'^(?:help|帮助)\s+master\s+([^\s]+)(?:\s+展开)?$', compact, flags=re.I)
    if m:
        return {'is_help': True, 'topic': 'master', 'expanded': expanded, 'provided_key': str(m.group(1) or '')}
    return {'is_help': False, 'topic': '', 'expanded': False, 'provided_key': ''}


def get_help_reply(content: str, user_id: str | None, services: PluginServices) -> tuple[str | None, str | None]:
    parsed = parse_help_command(content, services=services)
    if not bool(parsed.get('is_help')):
        return None, None
    uid = str(user_id or '')
    topic = str(parsed.get('topic') or '')
    expanded = bool(parsed.get('expanded', False))
    services.audit('help_command_parsed', topic=topic, expanded=expanded, user_id=uid)
    if expanded:
        services.audit('help_expanded_requested', topic=topic, expanded=expanded, user_id=uid)
    if topic == 'deprecated_admin':
        services.audit('help_deprecated_admin_requested', user_id=uid)
        return '该帮助入口已停用喵。请使用 help 团长 / help 副团长。', 'help_deprecated_admin'
    if topic == 'basic':
        services.audit('help_topic_resolved', topic=topic, expanded=expanded, user_id=uid)
        return _basic_help_reply(expanded), 'help_basic'
    if topic == 'deputy':
        services.audit('help_topic_resolved', topic=topic, expanded=expanded, user_id=uid)
        return _deputy_help_reply(expanded), 'help_deputy'
    if topic == 'leader':
        services.audit('help_topic_resolved', topic=topic, expanded=expanded, user_id=uid)
        return _leader_help_reply(expanded), 'help_leader'
    if topic in TOPIC_HELP_ALIASES:
        services.audit('help_topic_resolved', topic=topic, expanded=expanded, user_id=uid)
        return _topic_help_reply(topic, expanded, services), f'help_{topic}'
    if topic == 'master':
        if services.framework_bridge().is_system_master(uid):
            services.audit('help_master_bypass_for_system_master', topic=topic, expanded=expanded, user_id=uid, key_valid=True, bypass=True)
            services.audit('help_topic_resolved', topic=topic, expanded=expanded, user_id=uid)
            return _master_help_reply(expanded), 'help_master'
        key = str(parsed.get('provided_key') or '')
        if not key:
            services.audit('help_master_key_missing', topic=topic, expanded=expanded, user_id=uid, key_valid=False)
            return 'Master 帮助需要密钥喵。', 'help_master_key_missing'
        if key != _master_help_key(services):
            services.audit('help_master_key_invalid', topic=topic, expanded=expanded, user_id=uid, key_valid=False)
            return 'Master 帮助密钥不正确喵。', 'help_master_key_invalid'
        services.audit('help_master_key_valid', topic=topic, expanded=expanded, user_id=uid, key_valid=True)
        services.audit('help_topic_resolved', topic=topic, expanded=expanded, user_id=uid)
        return _master_help_reply(expanded), 'help_master'
    return None, None
