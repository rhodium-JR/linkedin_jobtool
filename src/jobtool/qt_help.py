"""Compact keyboard-accessible contextual explanations."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QToolButton, QMessageBox


def set_help(button,topic,description):
    button.setAccessibleName("Information: "+topic)
    button.setAccessibleDescription(description)
    button.setToolTip(description)
    button.help_topic=topic
    button.help_description=description


def information_button(parent,topic,description):
    button=QToolButton(parent)
    button.setText("i")
    button.setFixedWidth(25)
    button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    set_help(button,topic,description)
    button.clicked.connect(lambda:QMessageBox.information(parent,button.help_topic,button.help_description))
    return button
