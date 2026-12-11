"""Speech-to-text, shared by voice commands and timeline recordings.

Kept outside dashboard.src.ai so the timeline can transcribe recordings
without importing anything that could reach the home agent or the printer.
Nothing here may import dashboard.src.ai or dashboard.src.prints.
"""
