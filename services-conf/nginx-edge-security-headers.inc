# Canonical browser/transport headers and the request id for every HTTPS
# response nginx emits.
# HSTS preload stays off until every relevant subdomain is permanently HTTPS-only.
add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
add_header X-Content-Type-Options "nosniff" always;
add_header Referrer-Policy "same-origin" always;
add_header Cross-Origin-Opener-Policy "same-origin" always;
add_header Permissions-Policy "accelerometer=(), autoplay=(), bluetooth=(), camera=(), clipboard-read=(), clipboard-write=(), display-capture=(), encrypted-media=(), fullscreen=(), gamepad=(), geolocation=(), gyroscope=(), interest-cohort=(), magnetometer=(), microphone=(), midi=(), payment=(), picture-in-picture=(), publickey-credentials-get=(), screen-wake-lock=(), sync-xhr=(), usb=(), xr-spatial-tracking=()" always;
add_header X-Frame-Options "SAMEORIGIN" always;
# Same id as the access log rid= field and the X-Request-ID sent to Django.
add_header X-Request-ID $request_id always;
