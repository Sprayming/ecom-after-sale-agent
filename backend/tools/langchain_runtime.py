"""买家域：把工具契约包装成 LangChain StructuredTool。

LangChain 看到的是 StructuredTool（name/description/args schema），
每个工具内部仍回到后端 execute_tool_action 跑三道安全闸。
返回 JSON 是为了让调试台稳定解析 Observation，不是 LangChain 的强制写法。
"""

from __future__ import annotations

from langchain_core.tools import StructuredTool

from api.schemas import ChatRequest, ToolAction
from prompts.loader import prompt_manager
from tools.contracts import TOOL_SPECS
from tools.tool_runtime import execute_tool_action


def render_tool_system_prompt() -> str:
    """工具调用阶段的 system prompt：由 Prompt Registry 按 needs_business_tools 选择。"""

    fragments = prompt_manager.select_fragments(
        {"phase": "final_answer", "needs_business_tools": True}
    )
    return prompt_manager.render_system_prompt(fragments)


def tool_action_reason(tool_name: str) -> str:
    """给调试台展示本轮工具调用原因（教学文案，非生产必需）。"""
    reasons = {
        "get_promotion_progress": "用户询问活动完成度，LangChain 选择活动进度工具。",
        "get_buyer_order_count": "用户询问单量，LangChain 选择买家单量工具。",
        "get_promotion_qualification": "用户询问活动资格，LangChain 选择资格判定工具。",
        "get_refund_status": "用户询问退款进度，LangChain 选择只读退款状态工具。",
        "get_order_status": "用户询问订单状态，LangChain 选择订单查询工具。",
        "get_logistics_record": "用户询问签收记录，LangChain 选择签收查询工具。",
        "get_payment_summary": "用户询问消费统计，LangChain 选择消费汇总工具。",
    }
    return reasons.get(tool_name, "LangChain 根据工具描述选择本轮工具。")


def build_langchain_tools(request: ChatRequest) -> list[StructuredTool]:
    """把 7 个买家域只读工具暴露给 LangChain，执行收口到 execute_tool_action。"""

    def _make_tool(name: str, spec):
        required = spec.required
        schema = spec.parameters_schema

        # 按工具的参数动态构造函数签名，让 LangChain 能正确生成 tool_calls
        if name == "get_promotion_progress":
            def get_promotion_progress(activity_id: str) -> str:
                obs = execute_tool_action(
                    ToolAction(tool_name="get_promotion_progress",
                               arguments={"activity_id": activity_id},
                               reason=tool_action_reason("get_promotion_progress")),
                    request,
                )
                return obs.model_dump_json()
            return StructuredTool.from_function(func=get_promotion_progress, name=name, description=spec.description)

        if name == "get_buyer_order_count":
            def get_buyer_order_count(time_range: str = "今日") -> str:
                obs = execute_tool_action(
                    ToolAction(tool_name="get_buyer_order_count",
                               arguments={"time_range": time_range},
                               reason=tool_action_reason("get_buyer_order_count")),
                    request,
                )
                return obs.model_dump_json()
            return StructuredTool.from_function(func=get_buyer_order_count, name=name, description=spec.description)

        if name == "get_promotion_qualification":
            def get_promotion_qualification(activity_id: str) -> str:
                obs = execute_tool_action(
                    ToolAction(tool_name="get_promotion_qualification",
                               arguments={"activity_id": activity_id},
                               reason=tool_action_reason("get_promotion_qualification")),
                    request,
                )
                return obs.model_dump_json()
            return StructuredTool.from_function(func=get_promotion_qualification, name=name, description=spec.description)

        if name == "get_refund_status":
            def get_refund_status(after_sale_id: str = "") -> str:
                obs = execute_tool_action(
                    ToolAction(tool_name="get_refund_status",
                               arguments={"after_sale_id": after_sale_id} if after_sale_id else {},
                               reason=tool_action_reason("get_refund_status")),
                    request,
                )
                return obs.model_dump_json()
            return StructuredTool.from_function(func=get_refund_status, name=name, description=spec.description)

        if name == "get_order_status":
            def get_order_status(status: str = "") -> str:
                obs = execute_tool_action(
                    ToolAction(tool_name="get_order_status",
                               arguments={"status": status} if status else {},
                               reason=tool_action_reason("get_order_status")),
                    request,
                )
                return obs.model_dump_json()
            return StructuredTool.from_function(func=get_order_status, name=name, description=spec.description)

        if name == "get_logistics_record":
            def get_logistics_record(order_id: str) -> str:
                obs = execute_tool_action(
                    ToolAction(tool_name="get_logistics_record",
                               arguments={"order_id": order_id},
                               reason=tool_action_reason("get_logistics_record")),
                    request,
                )
                return obs.model_dump_json()
            return StructuredTool.from_function(func=get_logistics_record, name=name, description=spec.description)

        if name == "get_payment_summary":
            def get_payment_summary(time_range: str = "本月") -> str:
                obs = execute_tool_action(
                    ToolAction(tool_name="get_payment_summary",
                               arguments={"time_range": time_range},
                               reason=tool_action_reason("get_payment_summary")),
                    request,
                )
                return obs.model_dump_json()
            return StructuredTool.from_function(func=get_payment_summary, name=name, description=spec.description)

        # 兜底（TOOL_SPECS 里有但没写包装的工具）
        def fallback(**kwargs) -> str:
            obs = execute_tool_action(
                ToolAction(tool_name=name, arguments=kwargs, reason=tool_action_reason(name)),
                request,
            )
            return obs.model_dump_json()
        return StructuredTool.from_function(func=fallback, name=name, description=spec.description)

    return [_make_tool(name, spec) for name, spec in TOOL_SPECS.items()]
