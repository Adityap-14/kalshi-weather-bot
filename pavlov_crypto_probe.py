"""DISCOVERY probe for the Pavlov Lab CRYPTO section. READ-ONLY (no orders).
Reuses the existing logged-in Playwright profile (same as pavlov_agent_scraper).
Loads /pavlov-lab, opens the PAVLOV AGENT tab, and dumps every button/chip name
+ a slice of body text so we can see what crypto controls exist before scraping.
"""
from pathlib import Path
from playwright.sync_api import sync_playwright

PROFILE_DIR = Path(r"C:\Reports\playwright-profile-pavlov")
URL = "https://purplesalmon.xyz/pavlov-lab"
LOGIN_MARKERS = ("Sign in", "Log in", "Continue with", "Connect Wallet")

with sync_playwright() as pw:
    ctx = pw.chromium.launch_persistent_context(
        user_data_dir=str(PROFILE_DIR), headless=True,
        viewport={"width": 1400, "height": 1600},
        user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
        args=["--disable-blink-features=AutomationControlled"],
        ignore_default_args=["--enable-automation"])
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_timeout(3500)
    try:
        page.wait_for_load_state("networkidle", timeout=12000)
    except Exception:
        pass
    body = page.locator("body").inner_text()
    if any(m in body for m in LOGIN_MARKERS) or "pavlov-lab" not in page.url.lower():
        print(f"[error] not logged in / wrong page url={page.url}")
        ctx.close(); raise SystemExit(2)

    OUT = Path(r"C:\Reports\PurpleSalmon\pavlov-crypto-probe.txt")
    log = []
    def w(s): log.append(str(s))

    # Diagnose the actual CRYPTO button node(s), then click via JS event sequence.
    w("=== CRYPTO button DOM diagnostic ===")
    diag = page.evaluate("""() => {
        const hits = [...document.querySelectorAll('button,a,[role=button],div,span')]
          .filter(e => (e.textContent||'').trim().toUpperCase().startsWith('CRYPTO')
                       && (e.textContent||'').length < 30);
        return hits.slice(0,6).map(e => ({tag:e.tagName, txt:(e.textContent||'').trim().slice(0,25),
            disabled:e.disabled||false, href:e.getAttribute('href')||'',
            cls:(e.className||'').toString().slice(0,60), html:e.outerHTML.slice(0,160)}));
    }""")
    for d in diag:
        w("  " + json.dumps(d, ensure_ascii=False))
    # click the best candidate via a full pointer event sequence (React-friendly)
    clicked = page.evaluate("""() => {
        const cand = [...document.querySelectorAll('button,a,[role=button]')]
          .find(e => (e.textContent||'').trim().toUpperCase().startsWith('CRYPTO') && (e.textContent||'').length<30);
        if(!cand) return 'no-candidate';
        const r = cand.getBoundingClientRect();
        for(const t of ['pointerdown','mousedown','pointerup','mouseup','click']){
          cand.dispatchEvent(new MouseEvent(t,{bubbles:true,cancelable:true,view:window,
            clientX:r.x+r.width/2, clientY:r.y+r.height/2}));
        }
        return 'dispatched:'+cand.tagName;
    }""")
    w(f"  click result: {clicked}")
    page.wait_for_timeout(5000)
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass
    after = page.locator("body").inner_text()
    w(f"  url={page.url}  bodyLen={len(after)}")
    w("\n=== CRYPTO TAB FULL BODY ===")
    w(after)

    w("=== URL after CRYPTO click: " + page.url)
    w("\n=== BUTTONS/CHIPS now visible ===")
    for b in page.get_by_role("button").all():
        try:
            t = (b.inner_text() or "").strip().replace("\n", " ")
            if t:
                w("  BTN: " + t[:90])
        except Exception:
            pass

    # if there is a Scan-style chip in the crypto view, fire it and wait
    for label in ("Scan Live Crypto", "Scan Crypto", "Scan"):
        try:
            page.get_by_text(label, exact=False).first.click(timeout=4000)
            w(f"\n[scan] clicked '{label}', waiting for report...")
            page.wait_for_timeout(8000)
            break
        except Exception:
            continue

    w("\n=== CRYPTO SECTION BODY TEXT ===")
    w(page.locator("body").inner_text())
    OUT.write_text("\n".join(log), encoding="utf-8")
    # ascii-safe console summary
    print("[ok] wrote", OUT, "(", len(OUT.read_text(encoding="utf-8")), "chars )")
    print("\n".join(log).encode("ascii", "replace").decode()[:3000])
    ctx.close()
