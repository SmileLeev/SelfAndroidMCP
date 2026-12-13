from __future__ import annotations

FORBIDDEN_ACTION_KEYWORDS = (
    "加入购物车",
    "加购",
    "立即购买",
    "立即抢购",
    "发起拼单",
    "参与拼单",
    "领券",
    "领取优惠券",
    "提交订单",
    "确认下单",
    "立即付款",
    "确认支付",
    "去支付",
    "修改账户",
    "发送消息",
)


def find_forbidden_action(text: str) -> str | None:
    """返回命中的只读禁止操作关键词，用于拦截交易与账号类点击。"""
    for keyword in FORBIDDEN_ACTION_KEYWORDS:
        if keyword in text:
            return keyword
    return None
