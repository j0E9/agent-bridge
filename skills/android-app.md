---
name: android-app
description: Building an Android app or an APK that people install on their phone or update.
---
**The app file**
- Keep the same package name (`applicationId`) and the same signing key for all versions, or phones refuse the update. Before you build, compare with the last APK: `apksigner verify --print-certs`. Never make a new key when one exists, and never put a key or its password in git.
- Raise `versionCode` with every APK you hand out, and `versionName` with every real change.
- Test the same kind of build that you give the user. A release build can fail where a debug build works, for example when code shrinking removes something.
- Target a current Android version, with `minSdk` 24 or higher unless the user needs older phones.

**On a real phone**
- `localhost` and `10.0.2.2` are not the computer: the phone needs an address it can reach. Show a clear message and a Retry button if the server is off.
- Plain `http` is blocked by default. Use `https`; allow `http` only for a test address, never for everything.
- Ask for a permission when it is needed, say why, and let the app go on when it is refused. Handle "Don't ask again".
- Mind the camera cut-out, gesture bar, keyboard, back gesture, turning the phone, and Android closing the app in the background.
- Do slow work off the main thread, and save input before the app is left.

**Before you hand it over**
1. Install it on an emulator over the previous version, with its data. It must update and still open.
2. Go through the main tasks. Then look at `adb logcat` for crashes.
3. Give one APK for each app, with a clear name, in the project folder. Say the version, what changed, and what the user must do. If an old version has to be removed first, say so, and that its data is lost.

Don't touch phones that are connected to the computer unless the user asked for it.
