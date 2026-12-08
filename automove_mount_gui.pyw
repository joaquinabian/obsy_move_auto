import os
import queue
import threading

import pythoncom
import wx

from automove_mount import StopRequested, run_move
from automove_mount_gui_class import AutoMoveMountFrame
from esp32_reset import reset_esp32


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "automove_config.ini")


class AutoMoveGui(AutoMoveMountFrame):
    def __init__(self):
        super().__init__()

        self.worker = None
        self.stop_event = None
        self.accept_ra_event = None
        self.current_target = None
        self.log_queue = queue.Queue()
        self.closing = False

        self.btn_marks.Bind(wx.EVT_BUTTON, self._on_marks)
        self.btn_park.Bind(wx.EVT_BUTTON, self._on_park)
        self.btn_stop.Bind(wx.EVT_BUTTON, self._on_stop)
        self.btn_accept_ra.Bind(wx.EVT_BUTTON, self._on_accept_ra)
        self.btn_reset_esp32.Bind(wx.EVT_BUTTON, self._on_reset_esp32)
        self.Bind(wx.EVT_CLOSE, self._on_close)

        self.log_timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_log_timer, self.log_timer)
        self.log_timer.Start(100)

    def _set_running(self, running):
        self.btn_marks.Enable(not running)
        self.btn_park.Enable(not running)
        self.btn_stop.Enable(running)
        self.btn_accept_ra.Enable(running)
        self.btn_reset_esp32.Enable(not running)

    def _log(self, text):
        self.log_queue.put(str(text))

    def _on_log_timer(self, event):
        lines = []
        try:
            while True:
                lines.append(self.log_queue.get_nowait())
        except queue.Empty:
            pass

        if lines:
            self.log_text.AppendText("\n".join(lines) + "\n")
            self.log_text.ShowPosition(self.log_text.GetLastPosition())

        if (self.closing and self.worker is not None
                and not self.worker.is_alive()):
            self.log_timer.Stop()
            self.Destroy()

    def _on_reset_esp32(self, event):
        if self.closing or (self.worker is not None and self.worker.is_alive()):
            return

        self.stop_event = None
        self.accept_ra_event = None
        self.current_target = None
        self._set_running(True)
        self.btn_stop.Disable()
        self.btn_accept_ra.Disable()
        self.status_label.SetLabel("Resetting ESP32...")
        self._log("ESP32 reset requested")

        self.worker = threading.Thread(target=self._reset_worker)
        self.worker.start()

    def _reset_worker(self):
        status = "ESP32 reset command completed"
        error_message = None

        try:
            self._log(reset_esp32())
            self._log("Check inclinometer with Dry run before moving")
        except Exception as exc:
            error_message = str(exc)
            self._log(f"ESP32 reset FAIL: {error_message}")
            status = "ESP32 reset failed"
        finally:
            wx.CallAfter(self._worker_finished, status, error_message)

    def _on_marks(self, event):
        self._start("marks")

    def _on_park(self, event):
        self._start("park")

    def _start(self, target):
        if self.worker is not None and self.worker.is_alive():
            return

        self.stop_event = threading.Event()
        self.accept_ra_event = threading.Event()
        self.current_target = target
        self._set_running(True)
        self.status_label.SetLabel(f"Moving to {target.upper()}...")
        self.log_text.Clear()

        self.worker = threading.Thread(
            target=self._worker,
            args=(target, self.stop_event, self.accept_ra_event,
                  self.dry_run_check.GetValue())
        )
        self.worker.start()

    def _worker(self, target, stop_event, accept_ra_event, dry_run):
        pythoncom.CoInitialize()
        status = "Done"
        error_message = None

        try:
            run_move(target, CONFIG_PATH, dry_run=dry_run,
                     stop_event=stop_event, accept_ra_event=accept_ra_event,
                     log=self._log)
        except StopRequested:
            self._log("STOP requested")
            status = "Stopped"
        except Exception as exc:
            error_message = str(exc)
            self._log(f"FAIL: {error_message}")
            status = "Failed"
        finally:
            pythoncom.CoUninitialize()
            wx.CallAfter(self._worker_finished, status, error_message)

    def _worker_finished(self, status, error_message):
        if self.closing:
            return
        self.current_target = None
        self.status_label.SetLabel(status)
        self._set_running(False)

        if error_message is not None and not self.closing:
            wx.MessageBox(error_message, "AutoMove", wx.OK | wx.ICON_ERROR,
                          parent=self)

    def _on_accept_ra(self, event):
        if self.current_target is not None and self.accept_ra_event is not None:
            self.accept_ra_event.set()
            self.btn_accept_ra.Disable()
            self.status_label.SetLabel("Accepting RA; continuing with DEC...")
            self._log("Accept RA requested")

    def _on_stop(self, event):
        if self.stop_event is not None:
            self.stop_event.set()
        self.status_label.SetLabel("Stopping...")
        self._log("STOP requested")

    def _on_close(self, event):
        if self.closing:
            if event.CanVeto():
                event.Veto()
            return

        if self.worker is None or not self.worker.is_alive():
            self.log_timer.Stop()
            self.Destroy()
            return

        self.closing = True
        if self.stop_event is not None:
            self.stop_event.set()
            self.status_label.SetLabel("Stopping...")
        else:
            self.status_label.SetLabel("Waiting for ESP32 reset...")
        self.btn_marks.Disable()
        self.btn_park.Disable()
        self.btn_accept_ra.Disable()
        self.btn_stop.Disable()
        self.btn_reset_esp32.Disable()
        self._log("Window close requested")

        if event.CanVeto():
            event.Veto()


class AutoMoveApp(wx.App):
    def OnInit(self):
        frame = AutoMoveGui()
        frame.Show()
        self.SetTopWindow(frame)
        return True


if __name__ == "__main__":
    app = AutoMoveApp(False)
    app.MainLoop()
