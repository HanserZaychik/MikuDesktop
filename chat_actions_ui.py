"""聊天内“轻指令卡片”的 Qt 确认控件（仅由主 GUI 进程导入）。"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from chat_actions import describe_proposal, validate_action_proposal


class ActionProposalCard(QFrame):
    """置于聊天输入框上方的非侵入轻指令确认卡片。"""

    confirmed = Signal(dict)
    dismissed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.proposal = None
        self.setObjectName("actionProposalCard")
        self.setStyleSheet(
            """
            QFrame#actionProposalCard {
                background: #eef7f1;
                border: 1px solid #bcd8c9;
                border-radius: 12px;
            }
            QLabel#actionTitle { color: #245f51; font-size: 12px; font-weight: 700; background: transparent; }
            QLabel#actionBody { color: #36574d; font-size: 12px; background: transparent; }
            """
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(6)

        self.title_label = QLabel()
        self.title_label.setObjectName("actionTitle")
        self.body_label = QLabel()
        self.body_label.setObjectName("actionBody")
        self.body_label.setWordWrap(True)
        self.body_label.setTextFormat(Qt.PlainText)
        layout.addWidget(self.title_label)
        layout.addWidget(self.body_label)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        self.cancel_button = QPushButton("暂不需要")
        self.cancel_button.clicked.connect(self._dismiss)
        self.confirm_button = QPushButton("确认")
        self.confirm_button.setObjectName("primary")
        self.confirm_button.clicked.connect(self._confirm)
        row.addWidget(self.cancel_button)
        row.addWidget(self.confirm_button)
        layout.addLayout(row)
        self.hide()

    def set_proposal(self, proposal):
        valid = validate_action_proposal(proposal)
        if valid is None:
            self.clear()
            return False
        title, body, confirm_text = describe_proposal(valid)
        if not title:
            self.clear()
            return False
        self.proposal = valid
        self.title_label.setText(title)
        self.body_label.setText(body)
        self.confirm_button.setText(confirm_text)
        self.show()
        return True

    def clear(self):
        self.proposal = None
        self.hide()

    def _confirm(self):
        if self.proposal is not None:
            payload = dict(self.proposal)
            self.clear()
            self.confirmed.emit(payload)

    def _dismiss(self):
        self.clear()
        self.dismissed.emit()
