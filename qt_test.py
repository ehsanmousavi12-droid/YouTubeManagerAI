import sys
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget,
    QVBoxLayout, QLabel, QPushButton
)
from PySide6.QtCore import Qt

app = QApplication(sys.argv)

window = QMainWindow()
window.setWindowTitle("YouTube Manager AI - Compatibility Test")
window.resize(800, 500)

central = QWidget()
layout = QVBoxLayout(central)

title = QLabel("YouTube Manager AI")
title.setAlignment(Qt.AlignmentFlag.AlignCenter)
title.setStyleSheet("font-size: 28px; font-weight: bold;")

message = QLabel(
    "Desktop framework test successful.\n\n"
    "Python, PySide6 and Qt are running."
)
message.setAlignment(Qt.AlignmentFlag.AlignCenter)

button = QPushButton("Test successful")
button.clicked.connect(lambda: message.setText(
    "Button interaction works correctly."
))

layout.addWidget(title)
layout.addWidget(message)
layout.addWidget(button)

window.setCentralWidget(central)
window.show()

print("Window created successfully.")
print("Python:", sys.version.split()[0])
print("PySide6:", __import__("PySide6").__version__)

sys.exit(app.exec())
