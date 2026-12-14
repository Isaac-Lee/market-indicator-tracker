"""비교할 매도 규칙 후보. 새 규칙은 여기에 SellRule 을 하나 더 넣으면 된다."""
from .engine import SellRule

RULES = [
    SellRule("hold4", "4주 보유 후 매도", hold_weeks=4),
    SellRule("hold13", "13주(약 3개월) 보유 후 매도", hold_weeks=13),
    SellRule("hold26", "26주(약 6개월) 보유 후 매도", hold_weeks=26),
    SellRule("hold52", "52주(약 1년) 보유 후 매도", hold_weeks=52),
    SellRule("sl8_tp20", "손절 -8% / 익절 +20%", stop_loss=0.08, take_profit=0.20),
    SellRule("sl10_tp40", "손절 -10% / 익절 +40%", stop_loss=0.10, take_profit=0.40),
    SellRule("trail10", "고점 대비 -10% 트레일링 스톱", trail=0.10),
    SellRule("trail15", "고점 대비 -15% 트레일링 스톱", trail=0.15),
    SellRule("trail20", "고점 대비 -20% 트레일링 스톱", trail=0.20),
    SellRule("ma20", "종가가 20일선 아래로 내려오면 매도", ma=20),
    SellRule("ma60", "종가가 60일선 아래로 내려오면 매도", ma=60),
    SellRule("stall8", "8주 동안 보유 중 최고가를 못 넘기면 매도", stall_weeks=8),
    SellRule("sl8_ma60", "손절 -8% + 60일선 이탈", stop_loss=0.08, ma=60),
    SellRule("sl8_trail20", "손절 -8% + 고점 대비 -20%", stop_loss=0.08, trail=0.20),
    SellRule("sl10_trail15_26w", "손절 -10% + 고점 대비 -15% + 최대 26주", stop_loss=0.10, trail=0.15, hold_weeks=26),
]

# 2차 실험에서 쓴 ATR(평균 진폭) 기반 규칙. 기본 비교(all)에는 넣지 않는다.
EXTRA = [
    SellRule("atr2_3", "ATR 2배 손절 + 고점 대비 ATR 3배 트레일링", atr_stop=2, atr_trail=3),
    SellRule("atr_t4", "고점 대비 ATR 4배 트레일링", atr_trail=4),
    SellRule("atr2_t4_26w", "ATR 2배 손절 + ATR 4배 트레일링 + 최대 26주", atr_stop=2, atr_trail=4, hold_weeks=26),
]

BY_NAME = {r.name: r for r in RULES + EXTRA}
