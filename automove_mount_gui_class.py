import wx


class AutoMoveMountFrame(wx.Frame):
    def __init__(self, parent=None):
        super().__init__(parent, title="Obsy AutoMove", size=(760, 520))
        self.SetMinSize((680, 420))

        panel = wx.Panel(self)
        main_sizer = wx.BoxSizer(wx.VERTICAL)
        controls_sizer = wx.GridBagSizer(vgap=6, hgap=8)

        self.btn_marks = wx.Button(panel, label="Move to MARKS", size=(150, -1))
        self.btn_park = wx.Button(panel, label="Move to PARK", size=(150, -1))
        self.btn_stop = wx.Button(panel, label="STOP", size=(150, -1))
        self.btn_stop.Disable()

        self.dry_run_check = wx.CheckBox(panel, label="Dry run")

        self.btn_accept_ra = wx.Button(
            panel, label="Accept RA / Continue DEC", size=(308, -1)
        )
        self.btn_accept_ra.Disable()
        self.btn_reset_esp32 = wx.Button(panel, label="Reset ESP32", size=(150, -1))

        controls_sizer.Add(self.btn_marks, pos=(0, 0), flag=wx.EXPAND)
        controls_sizer.Add(self.btn_park, pos=(0, 1), flag=wx.EXPAND)
        controls_sizer.Add(self.btn_stop, pos=(0, 2), flag=wx.EXPAND)
        controls_sizer.Add(self.dry_run_check, pos=(0, 3),
                           flag=wx.ALIGN_CENTER_VERTICAL | wx.LEFT, border=4)
        controls_sizer.Add(self.btn_accept_ra, pos=(1, 0), span=(1, 2),
                           flag=wx.EXPAND)
        controls_sizer.Add(self.btn_reset_esp32, pos=(1, 2), flag=wx.EXPAND)

        self.status_label = wx.StaticText(panel, label="Idle")

        self.log_text = wx.TextCtrl(
            panel, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_DONTWRAP
        )
        log_font = wx.Font(9, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL,
                           wx.FONTWEIGHT_NORMAL)
        self.log_text.SetFont(log_font)

        main_sizer.Add(controls_sizer, 0, wx.ALL, 10)
        main_sizer.Add(self.status_label, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 16)
        main_sizer.Add(self.log_text, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM,
                       10)

        panel.SetSizer(main_sizer)
