# Add-on updates: as NVDA starts, or from the button in the DECtalk Express
# settings, looks for a newer version among the add-on's releases on GitHub
# and installs it if the user wants it. The download is checked against the
# SHA-256 GitHub gives for it. A version the user turns down is not offered at
# startup again, and the check at startup can be turned off in the settings.
# Modelled on the ElevenLabs TTS add-on's update check.

import hashlib
import importlib
import json
import os
import re
import shutil
import tempfile
import threading

import addonHandler
import globalVars
import gui
import queueHandler
import ui
import wx
from addonHandler import addonVersionCheck
from logHandler import log

from . import _download

# MessageDialog was added in NVDA 2025.1; older versions use gui.messageBox.
try:
	from gui.message import DefaultButton, DialogType, MessageDialog, ReturnCode
except ImportError:
	MessageDialog = None

RELEASE_URL = "https://api.github.com/repos/akse0435/dtexp-nvda/releases/latest"
#: Seconds after NVDA starts before the check, so it doesn't hold back startup.
STARTUP_DELAY = 10
TITLE = "DECtalk Express update"
#: In NVDA's configuration folder: whether to check at startup, and the version turned down.
STATE_FILE = "dectalkExpressUpdate.json"
#: How GitHub gives the SHA-256 of a release's file.
_DIGEST = re.compile(r"sha256:([0-9a-f]{64})", re.IGNORECASE)

#: Held while a check or update runs, so they can't overlap.
_busy = threading.Lock()


def checkAtStartup():
	"""Checks for an update soon after startup, if add-ons can be installed and the check is on."""
	if globalVars.appArgs.secure or getattr(globalVars.appArgs, "launcher", False) or not autoCheck():
		return
	timer = threading.Timer(STARTUP_DELAY, _startCheck, args=(False,))
	timer.daemon = True
	timer.start()


def check():
	"""Checks because the user asked; also says when there is no update."""
	if not _startCheck(True):
		ui.message("A check is already running")
		return
	ui.message("Checking for updates")


def autoCheck():
	"""Whether to check as NVDA starts."""
	return _loadState().get("autoCheck") is not False


def setAutoCheck(on):
	if on != autoCheck():
		_saveState("autoCheck", on)


def _loadState():
	try:
		with open(os.path.join(globalVars.appArgs.configPath, STATE_FILE), "r", encoding="utf-8") as f:
			state = json.load(f)
	except (OSError, ValueError):
		return {}
	return state if isinstance(state, dict) else {}


def _saveState(name, value):
	state = _loadState()
	if state.get(name) == value:
		return
	state[name] = value
	path = os.path.join(globalVars.appArgs.configPath, STATE_FILE)
	try:
		# In one step, so a crash can't leave half a file.
		with open(path + ".tmp", "w", encoding="utf-8") as f:
			json.dump(state, f)
		os.replace(path + ".tmp", path)
	except OSError:
		log.error("DECtalk Express: could not save %s" % path, exc_info=True)


def _startCheck(manual):
	"""Checks in the background; False if a check or update is already running."""
	if not _busy.acquire(False):
		return False
	thread = threading.Thread(target=_check, args=(manual,), name="DECtalkExpressUpdateCheck")
	thread.daemon = True
	thread.start()
	return True


def _check(manual):
	try:
		addon = addonHandler.getCodeAddon()
		current = addon.manifest["version"]
		release = _latestRelease(addon.name)
	except Exception:
		_busy.release()
		if not manual:
			# Often just offline, and the user didn't ask.
			log.debugWarning("DECtalk Express: could not check for updates", exc_info=True)
			return
		log.error("DECtalk Express: could not check for updates", exc_info=True)
		_speak("Could not check for updates. See the NVDA log for details.")
		return
	if release is None or _versionKey(release[0]) <= _versionKey(current):
		_busy.release()
		log.debug("DECtalk Express: no update; %s is installed, %s released" % (
			current, release[0] if release else "none"))
		if manual:
			_speak("You have the newest version of the DECtalk Express add-on.")
		return
	if not manual and release[0] == _loadState().get("declined"):
		# Turned down before; offered again only when the user asks.
		_busy.release()
		log.debug("DECtalk Express: no offer; version %s was turned down" % release[0])
		return
	wx.CallAfter(_offer, addon.name, release, current, manual)


def _latestRelease(name):
	"""(version, download URL, SHA-256 or None) of the add-on in the latest release, or None."""
	response = _download._open(RELEASE_URL)
	try:
		data = json.loads(response.read().decode("utf-8"))
	finally:
		response.close()
	# The release workflow names the file <name>-<version>.nvda-addon.
	pattern = re.compile(r"%s-(\d[\w.-]*)\.nvda-addon" % re.escape(name), re.IGNORECASE)
	for asset in data.get("assets") or ():
		match = pattern.fullmatch(asset.get("name") or "")
		if match and asset.get("browser_download_url"):
			digest = _DIGEST.fullmatch(asset.get("digest") or "")
			return match.group(1), asset["browser_download_url"], digest and digest.group(1).lower()
	return None


def _formatVersion(version):
	return ".".join(str(number) for number in version)


def _versionKey(version):
	"""Compares versions by their numbers, e.g. 1.10 after 1.9."""
	return tuple(int(number) for number in re.findall(r"\d+", version))


def _offer(name, release, current, manual):
	"""Asks whether to update, and if so downloads it. On the main thread."""
	version = release[0]
	try:
		installed = _isInstalled(name, version)
		update = not installed and _ask(
			"Version %s of the DECtalk Express add-on is available. You have version %s. "
			"Do you want to update now?" % (version, current)
		)
	except Exception:
		# _busy must not stay held, or no check could run until NVDA restarts.
		log.error("DECtalk Express: could not offer version %s" % version, exc_info=True)
		installed = update = False
	else:
		if not installed:
			# Turned down, it isn't offered at startup again; a yes forgets that.
			_saveState("declined", None if update else version)
	if not update:
		_busy.release()
		if installed and manual:
			# Installed already, and waiting for NVDA to restart.
			_promptRestart()
		return
	ui.message("Downloading the update")
	thread = threading.Thread(target=_fetch, args=(name,) + tuple(release), name="DECtalkExpressUpdateDownload")
	thread.daemon = True
	thread.start()


def _isInstalled(name, version):
	"""Whether this or a newer version is installed, waiting for NVDA to restart."""
	return any(
		addon.isPendingInstall and addon.name.lower() == name.lower()
		and _versionKey(addon.manifest["version"]) >= _versionKey(version)
		for addon in addonHandler.getAvailableAddons()
	)


def _fetch(name, version, url, sha256):
	handle, path = tempfile.mkstemp(prefix="%s-%s-" % (name, version), suffix=".nvda-addon")
	os.close(handle)
	try:
		# Nothing is installed that can't be checked.
		if not sha256:
			raise ValueError("GitHub gives no SHA-256 for %s" % url)
		response = _download._open(url)
		try:
			with open(path, "wb") as f:
				shutil.copyfileobj(response, f)
		finally:
			response.close()
		got = _fileSha256(path)
		if got != sha256:
			raise ValueError("SHA-256 is %s, expected %s" % (got, sha256))
	except Exception:
		log.error("DECtalk Express: could not download %s" % url, exc_info=True)
		_remove(path)
		_busy.release()
		wx.CallAfter(_showError, "The update could not be downloaded. See the NVDA log for details.")
		return
	wx.CallAfter(_install, version, path)


def _fileSha256(path):
	digest = hashlib.sha256()
	with open(path, "rb") as f:
		for chunk in iter(lambda: f.read(65536), b""):
			digest.update(chunk)
	return digest.hexdigest()


def _install(version, path):
	"""Installs the download, deletes it and offers a restart. On the main thread."""
	try:
		bundle = addonHandler.AddonBundle(path)
		if not addonVersionCheck.isAddonCompatible(bundle):
			log.warning(
				"DECtalk Express: version %s needs at least NVDA %s and was tested up to %s, so it isn't installed" % (
					version, _formatVersion(bundle.minimumNVDAVersion), _formatVersion(bundle.lastTestedNVDAVersion))
			)
			_showError("Version %s of the DECtalk Express add-on can't be used with this version of NVDA." % version)
			return
		_installBundle(path, bundle)
	except Exception:
		log.error("DECtalk Express: could not install %s" % path, exc_info=True)
		_showError("The update could not be installed. See the NVDA log for details.")
		return
	finally:
		_remove(path)
		_busy.release()
	log.info("DECtalk Express: version %s is installed and used once NVDA restarts" % version)
	_promptRestart()


def _promptRestart():
	# Not imported with gui in every NVDA version.
	from gui import addonGui

	addonGui.promptUserForRestart()


def _installBundle(path, bundle):
	"""Installs `bundle` in place of the running version, as the add-on store does,
	but without its questions. Raises if that fails."""
	# Renamed from _addonStore in NVDA 2025.1.
	for moduleName in ("addonStore.install", "_addonStore.install"):
		try:
			store = importlib.import_module(moduleName)
		except ImportError:
			continue
		store.installAddon(path)
		return
	# Before the add-on store (NVDA 2023.2): what the add-ons manager did.
	previous = next(
		(
			addon for addon in addonHandler.getAvailableAddons()
			if not addon.isPendingRemove and addon.name.lower() == bundle.name.lower()
		),
		None,
	)
	addonHandler.installAddonBundle(bundle)
	if previous is not None:
		previous.requestRemove()


def _remove(path):
	try:
		os.remove(path)
	except OSError:
		log.debugWarning("DECtalk Express: could not delete %s" % path, exc_info=True)


def _speak(text):
	"""ui.message from any thread."""
	queueHandler.queueFunction(queueHandler.eventQueue, ui.message, text)


def _showModal(dialog):
	# No parent: NVDA's main frame must make room for it, as gui.messageBox does.
	gui.mainFrame.prePopup()
	try:
		return dialog.ShowModal()
	finally:
		gui.mainFrame.postPopup()


def _ask(message):
	"""True if the user answers yes to `message`."""
	if MessageDialog is not None:
		dialog = MessageDialog(
			None, message, TITLE, dialogType=DialogType.STANDARD,
			buttons=(DefaultButton.YES, DefaultButton.NO),
		)
		return _showModal(dialog) == ReturnCode.YES
	return gui.messageBox(message, TITLE, wx.YES_NO | wx.ICON_QUESTION) == wx.YES


def _showError(message):
	if MessageDialog is not None:
		_showModal(MessageDialog(
			None, message, TITLE, dialogType=DialogType.ERROR, buttons=(DefaultButton.OK,),
		))
	else:
		gui.messageBox(message, TITLE, wx.OK | wx.ICON_ERROR)
