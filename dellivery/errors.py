"""Shared application errors."""


class ConversationError(Exception):
    def __init__(self, status: int) -> None:
        self.status = status
        super().__init__("Conversation request could not be completed")
