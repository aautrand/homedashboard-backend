"""End-to-end encryption between the iPhone app and the backend.

The app sends every request through Cloudflare, which decrypts HTTPS. To keep
Cloudflare from reading anything, the app seals the whole request (method,
path, headers and body) with AES-256-GCM under a key only the app and the
backend share. See docs/e2e.md for the format.
"""
