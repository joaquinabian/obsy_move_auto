import os
import queue
import threading
import pythoncom
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
from automove_mount import StopRequested, run_move


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "automove_config.ini")


class AutoMoveGui(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Obsy AutoMove")
        self.geometry("760x520")
        self.minsize(680, 420)

        self.worker = None
        self.stop_event = None
        self.accept_ra_event = None
        self.current_target = None
        self.log_queue = queue.Queue()
        self.closing = False

        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._poll_log)

    def _build(self):
        pad = {"padx": 8, "pady": 6}

        top = ttk.Frame(self)
        top.pack(fill="x", padx=10, pady=8)

        self.btn_marks = ttk.Button(top, text="Move to MARKS", width=18,
                                    command=lambda: self._start("marks")
                                    )
        self.btn_marks.grid(row=0, column=0, **pad)

        self.btn_park = ttk.Button(
            top, text="Move to PARK", width=18,
            command=lambda: self._start("park")
        )
        self.btn_park.grid(row=0, column=1, **pad)

        self.btn_stop = ttk.Button(top, text="STOP", width=18,
                                   command=self._stop, state="disabled"
                                   )
        self.btn_stop.grid(row=0, column=2, **pad)

        self.dry_run_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="Dry run", variable=self.dry_run_var
                        ).grid(row=0, column=3, sticky="w", **pad)

        self.btn_accept_ra = ttk.Button(
            top, text="Accept RA / Continue DEC", width=38,
            command=self._accept_ra, state="disabled"
        )
        self.btn_accept_ra.grid(row=1, column=0, columnspan=2, **pad)

        self.status_var = tk.StringVar(value="Idle")
        ttk.Label(self, textvariable=self.status_var).pack(
            fill="x", padx=16, pady=(0, 4)
        )

        self.log_text = scrolledtext.ScrolledText(
            self, height=22, wrap="none", font=("Consolas", 9)
        )
        self.log_text.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    def _set_running(self, running):
        state_run = "disabled" if running else "normal"
        state_stop = "normal" if running else "disabled"
        state_accept_ra = ("normal" if running
                           and self.current_target == "marks" else "disabled")
        self.btn_marks.configure(state=state_run)
        self.btn_park.configure(state=state_run)
        self.btn_accept_ra.configure(state=state_accept_ra)
        self.btn_stop.configure(state=state_stop)

    def _log(self, text):
        self.log_queue.put(str(text))

    def _poll_log(self):
        try:
            while True:
                line = self.log_queue.get_nowait()
                self.log_text.insert("end", line + "\n")
                self.log_text.see("end")
        except queue.Empty:
            pass
        self.after(100, self._poll_log)

    def _start(self, target):
        if self.worker is not None and self.worker.is_alive():
            return

        self.stop_event = threading.Event()
        self.accept_ra_event = threading.Event()
        self.current_target = target
        self._set_running(True)
        self.status_var.set(f"Moving to {target.upper()}...")
        self.log_text.delete("1.0", "end")

        self.worker = threading.Thread(
            target=self._worker,
            args=(target, self.stop_event, self.accept_ra_event,
                  self.dry_run_var.get()),
        )
        self.worker.start()

    def _show_error(self, message):
        messagebox.showerror("AutoMove", message)

    def _worker(self, target, stop_event, accept_ra_event, dry_run):
        pythoncom.CoInitialize()
        try:
            run_move(target, CONFIG_PATH, dry_run=dry_run,
                     stop_event=stop_event,
                     accept_ra_event=accept_ra_event, log=self._log
                     )
        except StopRequested:
            self._log("STOP requested")
            self.after(0, self.status_var.set, "Stopped")
        except Exception as exc:
            error_message = str(exc)
            self._log(f"FAIL: {error_message}")
            self.after(0, self.status_var.set, "Failed")
            self.after(0, self._show_error, error_message)
        else:
            self.after(0, self.status_var.set, "Done")
        finally:
            self.current_target = None
            self.after(0, self._set_running, False)
            pythoncom.CoUninitialize()

    def _accept_ra(self):
        if (self.current_target == "marks"
                and self.accept_ra_event is not None):
            self.accept_ra_event.set()
            self.btn_accept_ra.configure(state="disabled")
            self.status_var.set("Accepting RA; continuing with DEC...")
            self._log("Accept RA requested")

    def _stop(self):
        if self.stop_event is not None:
            self.stop_event.set()
        self.status_var.set("Stopping...")
        self._log("STOP requested")

    def _on_close(self):
        if self.closing:
            return

        if self.worker is None or not self.worker.is_alive():
            super().destroy()
            return

        self.closing = True
        self.stop_event.set()
        self.status_var.set("Stopping...")

        self.btn_marks.configure(state="disabled")
        self.btn_park.configure(state="disabled")
        self.btn_accept_ra.configure(state="disabled")
        self.btn_stop.configure(state="disabled")

        self._log("Window close requested")
        self.after(100, self._close_when_stopped)

    def _close_when_stopped(self):
        if self.worker is not None and self.worker.is_alive():
            self.after(100, self._close_when_stopped)
            return

        super().destroy()


if __name__ == "__main__":
    AutoMoveGui().mainloop()
