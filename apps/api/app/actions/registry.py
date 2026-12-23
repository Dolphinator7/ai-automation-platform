from __future__ import annotations

from app.actions.base import Action


class UnknownActionError(ValueError):
    def __init__(self, action_type: str):
        self.action_type = action_type
        super().__init__("ACTION_TYPE_UNKNOWN")


class ActionRegistry:
    def __init__(self, actions: list[Action] | None = None):
        self._actions: dict[str, Action] = {}
        for action in actions or []:
            self.register(action)

    def register(self, action: Action) -> None:
        action_type = action.type.strip().upper()
        if not action_type:
            raise ValueError("ACTION_TYPE_INVALID")
        if action_type in self._actions:
            raise ValueError("ACTION_TYPE_ALREADY_REGISTERED")
        self._actions[action_type] = action

    def resolve(self, action_type: str) -> Action:
        normalized = action_type.strip().upper()
        try:
            return self._actions[normalized]
        except KeyError as exc:
            raise UnknownActionError(normalized) from exc

    def contains(self, action_type: str) -> bool:
        return action_type.strip().upper() in self._actions
