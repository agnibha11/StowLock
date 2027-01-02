"""The page in the browser after signing in to Google."""
import secrets

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>{title} - StowLock</title>
<link rel="icon" href="data:,">
<style nonce="{nonce}">
:root {{ --above: #e6ecf9; --below: #fafbfd; --card: #fff; --edge: #2b47961f; --text: #1c2333; --soft: #5b6478; }}
@media (prefers-color-scheme: dark) {{
  :root {{ --above: #1a2242; --below: #17181d; --card: #232734; --edge: #ffffff14; --text: #f2f4fa; --soft: #a7afc2; }}
}}
* {{ box-sizing: border-box; margin: 0; }}
body {{ min-height: 100vh; display: grid; place-items: center; padding: 24px; color: var(--text);
  background: linear-gradient(180deg, var(--above), var(--below) 55%) fixed;
  font: 16px/1.5 system-ui, "Segoe UI", Ubuntu, Cantarell, sans-serif; }}
main {{ width: 100%; max-width: 400px; padding: 44px 32px 40px; text-align: center; background: var(--card);
  border: 1px solid var(--edge); border-radius: 20px; box-shadow: 0 18px 50px #0f1a3d24;
  animation: rise 360ms cubic-bezier(0.2, 0, 0, 1) both; }}
svg {{ display: block; width: 64px; height: 64px; margin: 0 auto 22px; border-radius: 50%; background: {colour}; }}
path {{ fill: none; stroke: #fff; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round;
  stroke-dasharray: 30; animation: draw 420ms 260ms ease-out both; }}
h1 {{ font-size: 24px; line-height: 1.25; font-weight: 700; }}
p {{ margin-top: 8px; color: var(--soft); text-wrap: balance; }}
@keyframes rise {{ from {{ opacity: 0; transform: translateY(12px); }} }}
@keyframes draw {{ from {{ stroke-dashoffset: 30; }} }}
@media (prefers-reduced-motion: reduce) {{ main, path {{ animation: none; }} }}
</style>
</head>
<body>
<main>
<svg viewBox="0 0 24 24" aria-hidden="true"><path d="{sign}"/></svg>
<h1>{title}</h1>
<p>{text}</p>
</main>
<script nonce="{nonce}">history.replaceState(null, "", "/")</script>
</body>
</html>
"""


def page(good):
    """(headers, body). Nothing from the address gets into it, and the script takes the sign-in code out of there."""
    nonce = secrets.token_urlsafe(16)
    title, text, colour, sign = (
        ("You are signed in", "You can close this tab and go back to StowLock.", "#2e9e62", "M7 12.5l3.5 3.5 6.5-7.5")
        if good else
        ("Sign-in cancelled", "You can try again in StowLock.", "#6b7488", "M8 8l8 8M16 8l-8 8"))
    return ({"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store",
             "Content-Security-Policy": f"default-src 'none'; img-src data:; style-src 'nonce-{nonce}'; "
                                        f"script-src 'nonce-{nonce}'; base-uri 'none'; form-action 'none'; "
                                        "frame-ancestors 'none'"},
            PAGE.format(title=title, text=text, colour=colour, sign=sign, nonce=nonce).encode())
