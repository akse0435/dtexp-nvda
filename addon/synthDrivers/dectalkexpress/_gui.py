# DECtalk Express: changes to NVDA's voice settings panel.
#
# NVDA draws every numeric synthesizer setting as a slider and speaks a
# slider's position as a percentage of its range, so a sentence pause of 0 ms
# would read "16 %". For these settings of this driver the panel gets a spin
# box instead, where the value itself is typed.

import weakref

from logHandler import log

SYNTH_NAME = "dectalkexpress"
SPIN_SETTINGS = ("periodPause", "commaPause")

_installed = False


def _settingsOf(panel):
	getter = getattr(panel, "getSettings", None)
	if getter is not None:
		return getter()
	return getattr(panel, "driver", None)


def _isOurs(panel):
	try:
		return getattr(_settingsOf(panel), "name", None) == SYNTH_NAME
	except Exception:
		return False


def _makeSpinControl(panel, setting, storage):
	import wx
	from gui import guiHelper

	try:
		from gui.nvdaControls import SelectOnFocusSpinCtrl as SpinCtrl
	except Exception:
		SpinCtrl = wx.SpinCtrl
	value = int(getattr(storage, setting.id))
	labeled = guiHelper.LabeledControlHelper(
		panel,
		"%s:" % setting.displayNameWithAccelerator,
		SpinCtrl,
		min=int(setting.minVal),
		max=int(setting.maxVal),
		initial=value,
	)
	spin = labeled.control
	# NVDA updates the control through this name (_updateValueForControl calls
	# SetValue with the setting's value, which a spin box takes as well).
	setattr(panel, "%sSlider" % setting.id, spin)

	storageRef = weakref.ref(storage)

	def apply(evt, spin=spin, settingId=setting.id):
		evt.Skip()
		storage = storageRef()
		try:
			if storage is None or not spin.IsShownOnScreen():
				return
			value = int(spin.GetValue())
		except Exception:
			return
		if value != getattr(storage, settingId, None):
			setattr(storage, settingId, value)

	spin.Bind(wx.EVT_SPINCTRL, apply)
	spin.Bind(wx.EVT_TEXT, apply)
	try:
		panel.bindHelpEvent(panel._getSettingControlHelpId(setting.id), spin)
	except Exception:
		pass
	if getattr(panel, "lastControl", None):
		spin.MoveAfterInTabOrder(panel.lastControl)
	panel.lastControl = spin
	return labeled.sizer


def install():
	"""Make NVDA's settings panels draw a spin box for SPIN_SETTINGS of this
	driver. Every other setting, and every other driver, is left to NVDA."""
	global _installed
	if _installed:
		return
	_installed = True
	try:
		from gui import settingsDialogs
	except Exception:
		return
	for className in ("AutoSettingsMixin", "DriverSettingsMixin"):
		mixin = getattr(settingsDialogs, className, None)
		original = getattr(mixin, "_makeSliderSettingControl", None) if mixin else None
		if original is None or getattr(original, "_dectalkexpress", False):
			continue

		def patched(self, setting, *args, _original=original, **kwargs):
			if getattr(setting, "id", None) in SPIN_SETTINGS and _isOurs(self):
				try:
					storage = args[0] if args else kwargs.get("settingsStorage") or _settingsOf(self)
					return _makeSpinControl(self, setting, storage)
				except Exception:
					log.debugWarning("dectalkexpress: no spin box for %s" % setting.id, exc_info=True)
			return _original(self, setting, *args, **kwargs)

		patched._dectalkexpress = True
		setattr(mixin, "_makeSliderSettingControl", patched)
