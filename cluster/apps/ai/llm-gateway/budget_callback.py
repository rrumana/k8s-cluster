from fastapi import HTTPException
from litellm.integrations.custom_logger import CustomLogger
from budget_rules import apply_budget


class ReasoningBudgetPolicy(CustomLogger):
    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        if call_type not in ('completion', 'acompletion'):
            return data
        try:
            return apply_budget(data)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None


budget_policy = ReasoningBudgetPolicy()
