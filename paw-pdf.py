import sys
import fitz  # PyMuPDF
import numpy as np
from PIL import Image
import threading
from PyQt6.QtWidgets import (QApplication, QMainWindow, QLabel, QVBoxLayout, 
                             QWidget, QPushButton, QFileDialog, QRubberBand, 
                             QHBoxLayout, QScrollArea, QInputDialog, QMessageBox, 
                             QProgressBar, QSlider)
from PyQt6.QtCore import Qt, QRect, QPoint, pyqtSignal, QObject
from PyQt6.QtGui import QPixmap, QImage, QWheelEvent

class WorkerSignals(QObject):
    progress = pyqtSignal(int)
    finished = pyqtSignal(object)

class PDFCanvas(QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.rubberBand = QRubberBand(QRubberBand.Shape.Rectangle, self)
        self.origin = QPoint()
        self.last_mouse_pos = QPoint()
        self.scale_factor = 1.0
        self.main_window = parent

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.origin = event.pos()
            self.rubberBand.setGeometry(QRect(self.origin, self.origin).normalized())
            self.rubberBand.show()
        elif event.button() == Qt.MouseButton.RightButton:
            self.last_mouse_pos = event.globalPosition().toPoint()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.rubberBand.setGeometry(QRect(self.origin, event.pos()).normalized())
        elif event.buttons() & Qt.MouseButton.RightButton:
            delta = event.globalPosition().toPoint() - self.last_mouse_pos
            self.last_mouse_pos = event.globalPosition().toPoint()
            h_bar = self.main_window.scroll_area.horizontalScrollBar()
            v_bar = self.main_window.scroll_area.verticalScrollBar()
            h_bar.setValue(h_bar.value() - delta.x())
            v_bar.setValue(v_bar.value() - delta.y())

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.rubberBand.hide()
            rect = self.rubberBand.geometry()
            if rect.width() > 5 and rect.height() > 5:
                pdf_rect = fitz.Rect(
                    rect.left() / self.scale_factor, rect.top() / self.scale_factor,
                    rect.right() / self.scale_factor, rect.bottom() / self.scale_factor
                )
                self.main_window.handle_selection(pdf_rect)
        elif event.button() == Qt.MouseButton.RightButton:
            self.unsetCursor()

class PDFEditorApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Paw PDF - Professional Control")
        self.resize(1200, 950)
        self.setAcceptDrops(True)
        self.doc = None
        self.current_page_idx = 0
        self.history = []
        self.signals = WorkerSignals()

        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        layout = QVBoxLayout(central_widget)

        # Buttons
        toolbar = QHBoxLayout()
        btn_open = QPushButton("Open PDF")
        btn_open.clicked.connect(self.open_pdf_dialog)
        
        self.btn_undo = QPushButton("Undo")
        self.btn_undo.clicked.connect(self.undo_action)
        self.btn_undo.setEnabled(False)
        
        self.btn_run_custom = QPushButton("Clean (Use Slider DPI)")
        self.btn_run_custom.clicked.connect(lambda: self.start_heavy_clean(is_1000=False))
        
        self.btn_1000 = QPushButton("Monster 1000 DPI")
        self.btn_1000.clicked.connect(lambda: self.start_heavy_clean(is_1000=True))
        
        btn_save = QPushButton("Save PDF")
        btn_save.clicked.connect(self.save_pdf)
        
        toolbar.addWidget(btn_open)
        toolbar.addWidget(self.btn_undo)
        toolbar.addWidget(self.btn_run_custom)
        toolbar.addWidget(self.btn_1000)
        toolbar.addWidget(btn_save)
        layout.addLayout(toolbar)

        # DPI Slider
        dpi_layout = QHBoxLayout()
        dpi_layout.addWidget(QLabel("Target DPI:"))
        self.dpi_slider = QSlider(Qt.Orientation.Horizontal)
        self.dpi_slider.setRange(72, 1000)
        self.dpi_slider.setValue(300)
        self.dpi_label = QLabel("300 DPI")
        self.dpi_slider.valueChanged.connect(lambda v: self.dpi_label.setText(f"{v} DPI"))
        dpi_layout.addWidget(self.dpi_slider)
        dpi_layout.addWidget(self.dpi_label)
        layout.addLayout(dpi_layout)

        # Eraser Slider
        threshold_layout = QHBoxLayout()
        threshold_layout.addWidget(QLabel("Eraser Threshold (150-250):"))
        self.threshold_slider = QSlider(Qt.Orientation.Horizontal)
        self.threshold_slider.setRange(150, 250)
        self.threshold_slider.setValue(230)
        self.threshold_label = QLabel("230")
        self.threshold_slider.valueChanged.connect(lambda v: self.threshold_label.setText(str(v)))
        threshold_layout.addWidget(self.threshold_slider)
        threshold_layout.addWidget(self.threshold_label)
        layout.addLayout(threshold_layout)

        # Nav
        nav_bar = QHBoxLayout()
        self.btn_prev = QPushButton("<")
        self.btn_prev.clicked.connect(lambda: self.change_page(-1))
        self.page_label = QLabel("Page: 0/0")
        self.btn_next = QPushButton(">")
        self.btn_next.clicked.connect(lambda: self.change_page(1))
        nav_bar.addWidget(self.btn_prev)
        nav_bar.addWidget(self.page_label)
        nav_bar.addWidget(self.btn_next)
        layout.addLayout(nav_bar)

        self.scroll_area = QScrollArea()
        self.canvas = PDFCanvas(self)
        self.scroll_area.setWidget(self.canvas)
        layout.addWidget(self.scroll_area)

        self.progress = QProgressBar()
        self.progress.hide()
        layout.addWidget(self.progress)

        self.signals.progress.connect(self.progress.setValue)
        self.signals.finished.connect(self.on_clean_finished)

    # --- PDF CORE LOGIC ---
    def handle_selection(self, rect):
        if not self.doc: return
        
        # Ask the user what they want to do with this selection
        msg = QMessageBox()
        msg.setWindowTitle("Redaction Scope")
        msg.setText("Where should this redaction be applied?")
        btn_current = msg.addButton("Current Page", QMessageBox.ButtonRole.ActionRole)
        btn_all = msg.addButton("All Pages", QMessageBox.ButtonRole.ActionRole)
        btn_range = msg.addButton("Specific Range", QMessageBox.ButtonRole.ActionRole)
        msg.addButton(QMessageBox.StandardButton.Cancel)
        
        msg.exec()
        
        self.save_to_history()
        
        if msg.clickedButton() == btn_current:
            self.apply_redaction_to_range(rect, self.current_page_idx, self.current_page_idx)
        elif msg.clickedButton() == btn_all:
            self.apply_redaction_to_range(rect, 0, len(self.doc) - 1)
        elif msg.clickedButton() == btn_range:
            start_pg, ok1 = QInputDialog.getInt(self, "Range", "Start Page:", 1, 1, len(self.doc))
            end_pg, ok2 = QInputDialog.getInt(self, "Range", "End Page:", len(self.doc), 1, len(self.doc))
            if ok1 and ok2:
                self.apply_redaction_to_range(rect, start_pg - 1, end_pg - 1)
        
        self.render_page()

    def apply_redaction_to_range(self, rect, start, end):
        """Helper to loop through pages and apply the box."""
        for i in range(start, end + 1):
            page = self.doc[i]
            page.add_redact_annot(rect, fill=(1,1,1))
            page.apply_redactions()

    def start_heavy_clean(self, is_1000=False):
        if not self.doc: return
        self.save_to_history()
        dpi = 1000 if is_1000 else self.dpi_slider.value()
        
        self.btn_run_custom.setEnabled(False)
        self.btn_1000.setEnabled(False)
        self.progress.setRange(0, len(self.doc))
        self.progress.show()
        
        thread = threading.Thread(target=self.process_pdf_heavy, args=(dpi,), daemon=True)
        thread.start()

    def process_pdf_heavy(self, dpi):
        threshold = self.threshold_slider.value()
        new_doc = fitz.open()
        scale = dpi / 72.0 
        mat = fitz.Matrix(scale, scale)

        for i, page in enumerate(self.doc):
            pix = page.get_pixmap(matrix=mat)
            img_data = np.frombuffer(pix.samples, dtype=np.uint8).reshape((pix.height, pix.width, 3)).copy()
            
            avg_color = np.mean(img_data, axis=2)
            mask = avg_color > threshold
            img_data[mask] = [255, 255, 255]
            
            img = Image.fromarray(img_data)
            new_page = new_doc.new_page(width=page.rect.width, height=page.rect.height)
            new_page.insert_image(page.rect, stream=img.tobytes("jpeg", "RGB"))
            
            self.signals.progress.emit(i + 1)

        self.signals.finished.emit(new_doc)

    def on_clean_finished(self, new_doc):
        self.doc = new_doc
        self.btn_run_custom.setEnabled(True)
        self.btn_1000.setEnabled(True)
        self.progress.hide()
        self.render_page()

    # --- HELPERS ---
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls(): event.accept()
    def dropEvent(self, event):
        files = [u.toLocalFile() for u in event.mimeData().urls()]
        if files and files[0].lower().endswith(".pdf"): self.load_pdf(files[0])
    def load_pdf(self, path):
        self.doc = fitz.open(path)
        self.current_page_idx = 0
        self.render_page()
    def render_page(self):
        if not self.doc: return
        page = self.doc[self.current_page_idx]
        self.page_label.setText(f"Page: {self.current_page_idx + 1}/{len(self.doc)}")
        pix = page.get_pixmap(matrix=fitz.Matrix(self.canvas.scale_factor, self.canvas.scale_factor))
        qimg = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888)
        self.canvas.setPixmap(QPixmap.fromImage(qimg))
        self.canvas.setFixedSize(pix.width, pix.height)
    def open_pdf_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open", "", "PDF (*.pdf)")
        if path: self.load_pdf(path)
    def save_pdf(self):
        if self.doc:
            path, _ = QFileDialog.getSaveFileName(self, "Save", "paw_cleaned.pdf", "PDF (*.pdf)")
            if path: self.doc.save(path, garbage=4, deflate=True)
    def undo_action(self):
        if self.history:
            self.doc = fitz.open("pdf", self.history.pop())
            self.render_page()
            if not self.history: self.btn_undo.setEnabled(False)
    def save_to_history(self):
        if self.doc:
            self.history.append(self.doc.tobytes())
            self.btn_undo.setEnabled(True)
    def change_page(self, delta):
        if self.doc:
            new_idx = self.current_page_idx + delta
            if 0 <= new_idx < len(self.doc):
                self.current_page_idx = new_idx
                self.render_page()
    def wheelEvent(self, event: QWheelEvent):
        if event.modifiers() == Qt.KeyboardModifier.ControlModifier:
            if event.angleDelta().y() > 0: self.canvas.scale_factor += 0.1
            else: self.canvas.scale_factor = max(0.2, self.canvas.scale_factor - 0.1)
            self.render_page()

if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = PDFEditorApp()
    window.show()
    sys.exit(app.exec())
