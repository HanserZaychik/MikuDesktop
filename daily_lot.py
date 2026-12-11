"""每日花笺：结合四季、节气与天气的原创抽签逻辑及本地持久化。"""
from dataclasses import dataclass, replace
from datetime import date, datetime
import json
from pathlib import Path
import random

from settings_store import atomic_write_text
from solar_terms import TERM_NAMES, seasonal_effect


@dataclass(frozen=True)
class FlowerLot:
    id: str
    season: str          # spring / summer / autumn / winter
    flower: str          # 花名
    seal: str            # 两字印章
    rank: str            # 签级
    language: str        # 花语
    poem: str            # 签文
    yi: str              # 今日宜
    ji: str              # 今日忌
    accent: str          # 水彩主色
    weather_tags: tuple[str, ...] = ()
    poem_variants: tuple[str, ...] = ()


# 24 朵花各配 3 句温和诗意异签语录变体（含原签文，按日期序号平滑轮换，缓解长期重复感）
_POEM_VARIANTS_BY_ID: dict[str, tuple[str, str, str]] = {
    # 春 · 6 支
    "spr_cherry": (
        "风过枝头未留痕，好消息正沿着日光慢慢走近。",
        "檐前粉瓣落成轻拍，今天起手的第一步会格外顺意。",
        "春光刚好停在袖口，把心事放轻，温柔的事自会靠拢。",
    ),
    "spr_magnolia": (
        "一树玉盏映晴空，此刻拿定的主意会比预想更稳妥。",
        "素白花影照纸窗，先把念头理清，答案便水到渠成。",
        "风吹玉瓣不沾尘，保持这份澄明，琐事很难打乱你的步调。",
    ),
    "spr_begonia": (
        "微雨润过浅红瓣，慢慢做完一件小事便足够漂亮。",
        "花枝轻垂听细雨，稳稳守住手边半小时，便有踏实回甘。",
        "春意不争一时盛，一点点把待办磨亮，本身就很迷人。",
    ),
    "spr_apricot": (
        "巷口新晴风尚软，放轻节奏反而能碰见巧思。",
        "斜阳穿过杏花梢，换个松快的念头，灵感正从转角探头。",
        "暖风摇响青檐铃，不必绷得太紧，好点子偏爱松弛的时候。",
    ),
    "spr_wisteria": (
        "长廊花影摇成句，有人在屏幕一角陪你把今日过匀。",
        "垂藤细碎映微风，累了便靠在花荫下歇半拍，不必强撑。",
        "淡紫花穗轻晃着，慢慢说、慢慢写，这一天本就属于你的步调。",
    ),
    "spr_peony": (
        "春末余温犹在手，你默默攒下的耐心开始冒出新芽。",
        "层瓣舒展迎晴昼，前阵子静静耕耘的工夫，正悄悄开花。",
        "晚春风里藏笃定，相信自己的节拍，今日适宜向前迈一步。",
    ),
    # 夏 · 6 支
    "sum_jasmine": (
        "小窗一缕微凉香，心定下来，难题就先散了一半。",
        "素白花朵浸清茶，暑气再喧闹，桌角这一寸依然清凉自在。",
        "晚风捎来茉莉气，先把最轻的一步做好，后面自然顺流而下。",
    ),
    "sum_lotus": (
        "骤雨打叶珠自圆，外界嘈杂不妨先关在门外一小会儿。",
        "荷风送凉过水亭，守住手头这页书，心里自然清净明亮。",
        "绿盖托起一滴露，把纷扰先搁在案外，专注片刻便很酣畅。",
    ),
    "sum_hydrangea": (
        "雨意催开蓝紫瓣，换个角度看眼前事，会豁然开朗。",
        "团花沾露色愈柔，遇事绕个小弯，反而看见意料之外的风景。",
        "夏日阵雨来去快，歇口气的工夫，紧绷的眉心也跟着松开了。",
    ),
    "sum_morning_glory": (
        "竹架攀过半寸光，趁精神正好先拿下最顺手的一步。",
        "晨露未干花先展，迎着清爽天色起笔，整日节奏都会轻盈。",
        "青藤循着早风上，把今日最挂心的小事趁早落笔便安稳了。",
    ),
    "sum_gardenia": (
        "白瓣藏着旧时光，翻一翻手账或歌单会有小小惊喜。",
        "栀子幽香停案边，旧日里记下的好念头，今天依然闪着微光。",
        "夏昼绵长花色净，重温一首熟稔旋律，心境也会跟着柔软起来。",
    ),
    "sum_mimosa": (
        "日暮风轻羽叶拢，今天已经足够认真，晚上就交给放松。",
        "晚霞淡染粉绒花，白天的奔波可以妥帖合卷，留晚风陪你。",
        "合欢叶落暮色里，好好吃顿热饭、听两首歌，便是今日最好的句点。",
    ),
    # 秋 · 6 支
    "aut_osmanthus": (
        "风里忽来桂子香，前阵子埋下的伏笔正悄悄回甘。",
        "细碎金粟落满阶，你认真走过的每一步，都在秋风里结了微甜。",
        "凉风推窗闻甜香，不必等宏大时刻，眼前的点滴进展已值得欢喜。",
    ),
    "aut_chrysanthemum": (
        "薄凉天色最宜静思，按自己的步调走，不慌不忙。",
        "霜色清浅菊意明，把杂念逐一折好收起，手边思路便一目了然。",
        "秋云舒卷自有序，不必羡慕旁人疾行，稳稳前进最省心力。",
    ),
    "aut_maple": (
        "山色渐变心自明，今天适合给一件拖延已久的事画句号。",
        "丹叶初红风正好，果断收拢一段旧线头，心里立刻腾出清爽空地。",
        "晴秋爽利宜决断，干脆利落办妥眼前小事，余下时光都归轻松。",
    ),
    "aut_hibiscus": (
        "晨白暮粉皆成景，偶有小插曲反而带你拐进更好的路。",
        "水边芙蓉随光色，计划稍有变动也不必懊恼，顺势而为更从容。",
        "秋水照花柔且韧，留一点余地给意外，转机往往藏在柔和里。",
    ),
    "aut_cosmos": (
        "长风吹过格桑田，把心事折成纸飞机，今晚轻装上阵。",
        "粉白花影随风摇，今天不妨少一点自责，多给自己几分轻快。",
        "晴空高远云舒朗，抬头看两秒远方，胸口的闷气便随风散去。",
    ),
    "aut_reed": (
        "水岸飞雪照晚灯，不必每刻都满格，留三分空隙给呼吸。",
        "白苇轻摇秋水畔，允许自己慢半拍，留白处才长得出新的松弛。",
        "暮风拂过芦花穗，今天把重要事做完，剩下的时间安心发会儿呆吧。",
    ),
    # 冬 · 6 支
    "win_wintersweet": (
        "寒枝点亮一点鹅黄，越是安静的时节越能攒出底气。",
        "冻云深处暗香浮，手边一杯热茶相伴，再难的坎也能慢慢渡过。",
        "岁寒方见细心暖，静静守住灯下片刻，沉淀下来的全是力量。",
    ),
    "win_camellia": (
        "深绿叶间托绯红，你对热爱之物的坚持始终闪闪发亮。",
        "冬窗映雪茶花暖，心里那点不声张的热忱，足以照亮整个寒天。",
        "厚叶护花不怕冷，守护好自己喜欢的小事，本身就是很棒的底气。",
    ),
    "win_narcissus": (
        "一盏清水养幽香，理顺桌面和思绪，好运便有处安放。",
        "碧叶凌波映冬晴，花五分钟归整案头与待办，整个人都会轻快起来。",
        "清供一盆守素心，把杂乱先清出视线，好心情便跟着落座。",
    ),
    "win_plum": (
        "雪意未尽暗香先至，耐心再走一小段，窗外就要放晴。",
        "红蕊破寒报微暖，别小看今天迈出的半步，它正悄悄领你向暖处去。",
        "冻枝一点胭脂色，熬过沉闷的片刻，舒心的消息已在路上。",
    ),
    "win_pine": (
        "冬日短而灯火长，稳住手边一步，时间会替你作答。",
        "青针覆霜仍苍翠，不急于一天见效，日复一日的安稳最难得。",
        "松声沉静伴长夜，照顾好三餐与睡眠，远路正需要这般好底色。",
    ),
    "win_daphne": (
        "檐下风来袖带暖，今日无须大风大浪，平安顺遂便是上签。",
        "紫蕾吐芬伴清昼，一口热汤、一段好歌，微小确幸最能抚慰人心。",
        "寒风门外屋里温，今日无须勉强自己耀眼，安稳舒心就很圆满。",
    ),
}


_RAW_LOT_POOL: tuple[FlowerLot, ...] = (
    # 春 · 6 支
    FlowerLot("spr_cherry", "spring", "早樱", "花信", "上上签", "温柔的开端",
              "风过枝头未留痕，好消息正沿着日光慢慢走近。", "轻快开局、随手记下灵感", "急着赶路而忘了抬头", "#d88a96", ("clear", "mostly_clear", "breeze_spring")),
    FlowerLot("spr_magnolia", "spring", "白玉兰", "清晏", "花信吉", "澄明与坦荡",
              "一树玉盏映晴空，此刻拿定的主意会比预想更稳妥。", "整理手头大事、清爽断舍离", "反复纠结细枝末节", "#7ca492", ("clear", "cloudy")),
    FlowerLot("spr_begonia", "spring", "西府海棠", "韶光", "清风宜", "细水长流的欢喜",
              "微雨润过浅红瓣，慢慢做完一件小事便足够漂亮。", "专注半小时、喝一杯温茶", "同时铺开太多念头", "#d27f84", ("drizzle", "rain")),
    FlowerLot("spr_apricot", "spring", "杏花", "微澜", "晴岚顺", "如期而至的回应",
              "巷口新晴风尚软，放轻节奏反而能碰见巧思。", "听一首轻快老歌、出门走几步", "熬夜透支明天精神", "#d99b82", ("clear", "wind")),
    FlowerLot("spr_wisteria", "spring", "紫藤", "垂荫", "安澜吉", "安静的陪伴",
              "长廊花影摇成句，有人在屏幕一角陪你把今日过匀。", "和朋友聊两句、写一条手账", "把疲惫全闷在心里", "#9685b8", ("cloudy", "fog")),
    FlowerLot("spr_peony", "spring", "芍药", "芳时", "上上签", "盛放前的笃定",
              "春末余温犹在手，你默默攒下的耐心开始冒出新芽。", "推进一直想做的项目", "妄自菲薄", "#c9748b", ("clear", "mostly_clear")),

    # 夏 · 6 支
    FlowerLot("sum_jasmine", "summer", "茉莉", "素馨", "上上签", "清澈自在",
              "小窗一缕微凉香，心定下来，难题就先散了一半。", "早点收工、泡一壶冷泡茶", "在闷热里和自己较劲", "#6f9f8a", ("clear", "heat", "breeze_summer")),
    FlowerLot("sum_lotus", "summer", "青荷", "澄心", "清风宜", "不被喧嚣惊扰",
              "骤雨打叶珠自圆，外界嘈杂不妨先关在门外一小会儿。", "开启番茄钟安静读书", "被琐碎消息打断思路", "#5f9887", ("rain", "downpour", "thunder")),
    FlowerLot("sum_hydrangea", "summer", "绣球", "霖泽", "花信吉", "圆融与松弛",
              "雨意催开蓝紫瓣，换个角度看眼前事，会豁然开朗。", "午后小憩、给眼睛放个假", "硬撑着不休息", "#7492ba", ("drizzle", "rain", "cloudy")),
    FlowerLot("sum_morning_glory", "summer", "牵牛花", "晨露", "晴岚顺", "轻盈的新一天",
              "竹架攀过半寸光，趁精神正好先拿下最顺手的一步。", "上午搞定关键任务", "拖到深夜再补进度", "#6a88b5", ("clear", "heat")),
    FlowerLot("sum_gardenia", "summer", "栀子", "初夏", "安澜吉", "念念不忘的约定",
              "白瓣藏着旧时光，翻一翻手账或歌单会有小小惊喜。", "重温一首喜欢的歌", "忽略身体的口渴信号", "#7ba68c", ("mostly_clear", "cloudy")),
    FlowerLot("sum_mimosa", "summer", "合欢", "晚风", "小满安", "夕阳落下的松快",
              "日暮风轻羽叶拢，今天已经足够认真，晚上就交给放松。", "散步吹风、好好吃顿晚饭", "把白天的焦虑带进梦里", "#d68c89", ("wind", "clear")),

    # 秋 · 6 支
    FlowerLot("aut_osmanthus", "autumn", "金桂", "秋实", "上上签", "细碎而丰盈的收获",
              "风里忽来桂子香，前阵子埋下的伏笔正悄悄回甘。", "复盘收获、奖励自己一点甜", "忽视已经取得的进展", "#c99748", ("clear", "breeze_autumn")),
    FlowerLot("aut_chrysanthemum", "autumn", "霜菊", "淡泊", "清风宜", "从容不迫",
              "薄凉天色最宜静思，按自己的步调走，不慌不忙。", "写下清晰待办、逐项划掉", "跟别人的节奏攀比", "#b89056", ("cloudy", "fog")),
    FlowerLot("aut_maple", "autumn", "青枫", "霜叶", "花信吉", "热烈而清醒",
              "山色渐变心自明，今天适合给一件拖延已久的事画句号。", "果断收尾一项旧任务", "犹豫不决错过时机", "#c26c5c", ("clear", "wind")),
    FlowerLot("aut_hibiscus", "autumn", "木芙蓉", "朝暮", "晴岚顺", "柔韧的转机",
              "晨白暮粉皆成景，偶有小插曲反而带你拐进更好的路。", "保持弹性、顺势调整计划", "为突发小状况懊恼", "#cf8796", ("drizzle", "rain", "cloudy")),
    FlowerLot("aut_cosmos", "autumn", "秋英", "晴空", "安澜吉", "轻巧的好心情",
              "长风吹过格桑田，把心事折成纸飞机，今晚轻装上阵。", "看几页闲书、早点伸懒腰", "久坐不动", "#be7b94", ("clear", "mostly_clear", "wind")),
    FlowerLot("aut_reed", "autumn", "芦花", "素秋", "小满安", "恰到好处的留白",
              "水岸飞雪照晚灯，不必每刻都满格，留三分空隙给呼吸。", "放慢语速、留一段发呆时间", "把日程排得密不透风", "#8c9a8d", ("fog", "cloudy")),

    # 冬 · 6 支
    FlowerLot("win_wintersweet", "winter", "蜡梅", "岁寒", "上上签", "沉静里的笃行",
              "寒枝点亮一点鹅黄，越是安静的时节越能攒出底气。", "泡一杯热饮、安心攻克难关", "着凉受风", "#c79e4b", ("clear", "snow", "winter", "breeze_winter")),
    FlowerLot("win_camellia", "winter", "山茶", "暖冬", "花信吉", "不声张的炽热",
              "深绿叶间托绯红，你对热爱之物的坚持始终闪闪发亮。", "做一件纯粹让自己开心的事", "苛责自己不够完美", "#be6468", ("cloudy", "rain", "snow")),
    FlowerLot("win_narcissus", "winter", "水仙", "凌波", "清风宜", "清雅与新生",
              "一盏清水养幽香，理顺桌面和思绪，好运便有处安放。", "整理桌面与文档", "杂事堆成一团", "#6b998e", ("clear", "mostly_clear")),
    FlowerLot("win_plum", "winter", "红梅", "春讯", "晴岚顺", "转角见暖意",
              "雪意未尽暗香先至，耐心再走一小段，窗外就要放晴。", "写一句鼓励自己的话", "因为寒冷而缩回壳里", "#c46d7a", ("snow", "winter", "fog")),
    FlowerLot("win_pine", "winter", "青松", "常青", "安澜吉", "稳稳的底色",
              "冬日短而灯火长，稳住手边一步，时间会替你作答。", "按时吃饭、早点休息", "急于求成", "#588673", ("cloudy", "wind")),
    FlowerLot("win_daphne", "winter", "瑞香", "清欢", "小满安", "微小确幸",
              "檐下风来袖带暖，今日无须大风大浪，平安顺遂便是上签。", "和 Miku 聊两句闲话", "忘记照顾自己", "#9a7ea6", ("clear", "drizzle", "cloudy")),
)

LOT_POOL: tuple[FlowerLot, ...] = tuple(
    replace(lot, poem_variants=_POEM_VARIANTS_BY_ID.get(lot.id, (lot.poem,)))
    for lot in _RAW_LOT_POOL
)

_BY_ID = {lot.id: lot for lot in LOT_POOL}


def _coerce_lot_day(day_or_dt) -> date:
    if isinstance(day_or_dt, datetime):
        return day_or_dt.date()
    if isinstance(day_or_dt, date):
        return day_or_dt
    raw = str(day_or_dt or "").strip()
    if len(raw) >= 10:
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            pass
    return datetime.now().date()


def lot_poem_for_day(lot: FlowerLot, day_or_dt) -> str:
    """按日期序号在花笺 3 句温和诗意异签语录中平滑轮换，缓解单季重复感。"""
    variants = lot.poem_variants or (lot.poem,)
    idx = _coerce_lot_day(day_or_dt).toordinal() % len(variants)
    return variants[idx]


def resolve_lot_for_day(lot: FlowerLot, day_or_dt, *, variant_index: int | None = None) -> FlowerLot:
    """返回签文已按指定日期（或显式变体序号）轮换好的 FlowerLot 副本，原有键名与结构 100% 兼容。"""
    variants = lot.poem_variants or (lot.poem,)
    if variant_index is not None:
        idx = int(variant_index) % len(variants)
    else:
        idx = _coerce_lot_day(day_or_dt).toordinal() % len(variants)
    chosen = variants[idx]
    return lot if chosen == lot.poem else replace(lot, poem=chosen)


def season_for_month(month):
    if month in (3, 4, 5):
        return "spring"
    if month in (6, 7, 8):
        return "summer"
    if month in (9, 10, 11):
        return "autumn"
    return "winter"


def pick_lot(wall, weather="", rng=None):
    """按季节与天气自然加权抽取一支花笺。"""
    season = season_for_month(wall.month)
    weights = []
    for lot in LOT_POOL:
        w = 4.0 if lot.season == season else 1.0
        if weather and weather in lot.weather_tags:
            w += 3.0
        weights.append(w)
    chooser = rng or random.Random()
    return chooser.choices(LOT_POOL, weights=weights, k=1)[0]


class DailyLotStore:
    """每日一签本地持久化（按本地日期锁定结果，保留最近 30 条记录）。"""

    FILENAME = "daily_lot.json"

    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / self.FILENAME

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("days"), dict):
                return data
        except (OSError, ValueError, TypeError):
            pass
        return {"version": 1, "days": {}}

    def _save(self, data):
        # 仅保留最近 30 天记录，避免文件无限膨胀。
        days = data.get("days", {})
        if len(days) > 30:
            keep = sorted(days)[-30:]
            data["days"] = {k: days[k] for k in keep}
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        atomic_write_text(self.path, payload, encoding="utf-8")

    def today_record(self, wall):
        day = wall.date().isoformat()
        raw = self._load()["days"].get(day)
        if not isinstance(raw, dict):
            return None
        base_lot = _BY_ID.get(raw.get("lot_id"))
        if base_lot is None:
            return None
        v_idx = raw.get("variant_index") if isinstance(raw.get("variant_index"), int) else None
        lot = resolve_lot_for_day(base_lot, day, variant_index=v_idx)
        return {
            "day": day,
            "lot": lot,
            "term": raw.get("term", ""),
            "weather": raw.get("weather", ""),
            "saved_to_journal": bool(raw.get("saved_to_journal", False)),
        }

    def draw_today(self, wall, weather="", *, rng=None):
        """若今日已抽过则返回既有记录，否则抽取新花笺并按日期序号轮换异签语录落盘。"""
        existing = self.today_record(wall)
        if existing is not None:
            return existing, False
        day = wall.date().isoformat()
        base_lot = pick_lot(wall, weather=weather, rng=rng)
        variants = base_lot.poem_variants or (base_lot.poem,)
        variant_index = wall.date().toordinal() % len(variants)
        lot = resolve_lot_for_day(base_lot, day, variant_index=variant_index)
        term_key = seasonal_effect(wall)
        term_name = TERM_NAMES.get(term_key, "")
        data = self._load()
        data["days"][day] = {
            "lot_id": lot.id,
            "flower": lot.flower,
            "rank": lot.rank,
            "variant_index": variant_index,
            "term": term_name,
            "weather": weather,
            "drawn_at": wall.isoformat(timespec="seconds"),
            "saved_to_journal": False,
        }
        self._save(data)
        return {
            "day": day,
            "lot": lot,
            "term": term_name,
            "weather": weather,
            "saved_to_journal": False,
        }, True

    def mark_saved_to_journal(self, day_or_dt):
        if isinstance(day_or_dt, str):
            day = day_or_dt.strip()
        elif isinstance(day_or_dt, datetime):
            day = day_or_dt.date().isoformat()
        elif isinstance(day_or_dt, date):
            day = day_or_dt.isoformat()
        else:
            day = str(day_or_dt or "").strip()
        if not day:
            return False
        data = self._load()
        if day in data["days"]:
            data["days"][day]["saved_to_journal"] = True
            self._save(data)
            return True
        return False

    def recent_records(self, limit=7):
        days = self._load()["days"]
        out = []
        for day in sorted(days, reverse=True)[:limit]:
            raw = days[day]
            base_lot = _BY_ID.get(raw.get("lot_id"))
            if base_lot is not None:
                v_idx = raw.get("variant_index") if isinstance(raw.get("variant_index"), int) else None
                lot = resolve_lot_for_day(base_lot, day, variant_index=v_idx)
                out.append({"day": day, "lot": lot, "term": raw.get("term", "")})
        return out


def format_journal_entry(record):
    """格式化一条可供一键记入记忆手账的花笺文摘。"""
    lot = record["lot"]
    term = f" · {record['term']}" if record.get("term") else ""
    return f"【每日花笺 · {record['day']}{term}】{lot.flower}（{lot.rank} · {lot.language}）：{lot.poem} 宜：{lot.yi}。"
