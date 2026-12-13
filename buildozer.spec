[app]
title = TikTok Downloader
package.name = tiktokdl
package.domain = org.tiktokdl
source.dir = .
source.include_exts = py,mp4,png
version = 1.0
requirements = python3,kivy,pyjnius,yt-dlp,certifi,openssl
orientation = portrait
fullscreen = 0
android.permissions = INTERNET,WAKE_LOCK
android.api = 33
android.minapi = 24
android.ndk = 25b
android.ndk_api = 24
android.archs = arm64-v8a
android.accept_sdk_license = True
android.extra_manifest_application_arguments = ./extra_app_args.xml
icon.filename = %(source.dir)s/icon.png
p4a.branch = v2024.01.21

[buildozer]
log_level = 2
warn_on_root = 1
