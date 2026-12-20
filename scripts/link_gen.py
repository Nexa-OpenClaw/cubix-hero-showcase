#!/usr/bin/env python3
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from core import *  # noqa: F401,F403
from upgrade import ensure_family_address, _locale_prefix_from_url


def _parse_home_hub(resp_text: str, result: dict) -> bool:
    """Populates invite_link, address, capacity, members_count, available_slots from homeHubData."""
    next_data = extract_next_data_from_html(resp_text)
    if not next_data:
        return False
    pdata = (next_data.get("props") or {}).get("pageProps") or {}
    hub = pdata.get("homeHubData") or {}
    if not hub:
        return False
    token = hub.get("inviteToken")
    if token:
        result["invite_link"] = f"https://www.spotify.com/family/join/invite/{token}/"
    addr = hub.get("address")
    if isinstance(addr, str) and addr.strip():
        result["address"] = addr.strip()
    elif isinstance(addr, dict):
        line1 = addr.get("addressLine1") or addr.get("street") or addr.get("line1")
        if line1:
            result["address"] = str(line1).strip()
    cap = int(hub.get("maxCapacity", 6) or 6)
    result["capacity"] = cap
    members = hub.get("members") or []
    result["members_count"] = len(members)
    result["available_slots"] = max(0, cap - len(members))
    result["status"] = "SUCCESS"
    return True

# ---------------------------------------------------------------------------
# OPTION 2: LINK GENERATOR (link.py)
# ---------------------------------------------------------------------------
def generate_link_for_manager(account_idx: int, total_accounts: int, account_data: dict) -> dict:
    session = create_spotify_session(account_data["cookies"])
    raw_text = account_data.get("raw", "")

    result = {
        "index": account_idx,
        "total": total_accounts,
        "status": "UNKNOWN",
        "email": "Unknown",
        "country": "Unknown",
        "plan_name": "Premium Family",
        "invite_link": None,
        "address": "Not found",
        "members_count": 0,
        "capacity": 6,
        "available_slots": 0,
        "upcoming_payment": "None",
        "payment_history": [],
    }

    em = re.search(r"Email:\s*([^\r\n]+)", raw_text)
    if em:
        result["email"] = em.group(1).strip()
    cm = re.search(r"Country:\s*([^\r\n]+)", raw_text)
    if cm:
        result["country"] = cm.group(1).strip()

    try:
        resp = session.get("https://www.spotify.com/family/home-hub/", allow_redirects=True, timeout=12)
        if "login" in resp.url or resp.status_code != 200:
            result["status"] = "EXPIRED"
            return result

        locale_prefix = _locale_prefix_from_url(resp.url)
        _parse_home_hub(resp.text, result)

        # If address or invite link is missing, set a default address automatically and re-fetch
        if result["address"] == "Not found" or not result["invite_link"]:
            country = result["country"]
            if country == "Unknown" or len(country) != 2:
                try:
                    r_prof = session.get("https://www.spotify.com/api/account-settings/v1/profile", timeout=8)
                    if r_prof.status_code == 200:
                        pdata = r_prof.json().get("profile") or {}
                        if pdata.get("email"):
                            result["email"] = pdata["email"]
                        if pdata.get("country"):
                            country = str(pdata["country"]).upper()
                            result["country"] = country
                except Exception:
                    pass

            addr_ok, _ = ensure_family_address(session, locale_prefix=locale_prefix, country_code=country)
            if addr_ok:
                resp2 = session.get(
                    f"https://www.spotify.com{locale_prefix}/family/home-hub/",
                    allow_redirects=True,
                    timeout=12,
                )
                if "login" not in resp2.url and resp2.status_code == 200:
                    _parse_home_hub(resp2.text, result)
    except Exception:
        pass

    if result["status"] == "SUCCESS":
        try:
            r_pay = session.get("https://www.spotify.com/account/payment-history/", allow_redirects=True, timeout=12)
            if "login" not in r_pay.url and r_pay.status_code == 200:
                pay_next = extract_next_data_from_html(r_pay.text)
                if pay_next:
                    pay_props = pay_next.get("props", {}).get("pageProps", {})

                    pinfo = pay_props.get("paymentInfoSectionResult", {})
                    if pinfo and pinfo.get("card"):
                        sections = pinfo.get("card", {}).get("sections", [])
                        for s_item in sections:
                            msg = s_item.get("message", "").strip()
                            pm = s_item.get("paymentMethod", {})
                            pm_lbl = pm.get("label", "").strip()
                            pm_brand = pm.get("iconAltText", "").strip()
                            method_str = f"{pm_brand} {pm_lbl}".strip()
                            if msg:
                                result["upcoming_payment"] = f"{msg} ({method_str})" if method_str else msg
                                break

                    phist = pay_props.get("paymentHistoryResult", {})
                    invoices = phist.get("invoices", []) if phist else []
                    for inv in invoices:
                        d_sold = inv.get("formattedSoldAt") or "N/A"
                        amt = inv.get("formattedAmountSummary") or "N/A"
                        line_items = inv.get("lineItems", [])
                        item_names = []
                        item_status = "Paid"
                        if line_items:
                            for li in line_items:
                                name = li.get("product", {}).get("name") or li.get("product", {}).get("type")
                                if name:
                                    item_names.append(name)
                            st_obj = line_items[0].get("status", {})
                            item_status = st_obj.get("label") or "Paid"
                        item_name = ", ".join(item_names) if item_names else "Spotify Premium"
                        result["payment_history"].append({
                            "date": d_sold,
                            "item": item_name,
                            "amount": amt,
                            "status": item_status,
                        })
        except Exception:
            pass

        if result["upcoming_payment"] == "None":
            for h in result["payment_history"]:
                if "await" in h.get("status", "").lower():
                    result["upcoming_payment"] = f"Awaiting payment: {h.get('amount')} ({h.get('date')})"
                    break

        if result["upcoming_payment"] == "None":
            exp_date = None
            exp_match = re.search(r"EXPIRE\s*:\s*([^\r\n]+)", raw_text, re.IGNORECASE)
            if exp_match and exp_match.group(1).strip().upper() != "N/A":
                exp_date = exp_match.group(1).strip()
            else:
                fm = re.search(r"File:\s*([^\r\n]+)", raw_text)
                if fm:
                    rel_f = fm.group(1).strip()
                    for cand in (os.path.join(COOKIES_DIR, rel_f), os.path.join(SCRIPT_DIR, rel_f), rel_f):
                        if os.path.isfile(cand):
                            try:
                                with open(cand, "r", encoding="utf-8", errors="ignore") as f_orig:
                                    em = re.search(r"EXPIRE\s*:\s*([^\r\n]+)", f_orig.read(), re.IGNORECASE)
                                    if em and em.group(1).strip().upper() != "N/A":
                                        exp_date = em.group(1).strip()
                                        break
                            except Exception:
                                pass
            if exp_date:
                result["upcoming_payment"] = f"Single Payment (Expires {exp_date})"

        return result

    result["status"] = "FAILED"
    return result


def run_link_generator(
    results_dir: str = RESULTS_DIR,
    interactive: bool = True,
    progress_cb=None,
    log_cb=None,
    accounts_override: list = None,
    write_json: bool = True,
):
    if interactive:
        clear_console()
        render_banner()
        print(center_line(f"{WHITE_BOLD}>>> RUNNING /link-gen: FAMILY LINK GENERATOR{RESET}") + "\n")

    os.makedirs(results_dir, exist_ok=True)
    if accounts_override is not None:
        accounts = dedupe_accounts_by_sp_dc(accounts_override)
        source_label = "manager accounts"
    else:
        input_file = os.path.join(results_dir, "manager.txt")
        if not os.path.exists(input_file):
            msg = "No manager file found at results/manager.txt! Run Check first."
            if log_cb:
                log_cb(f"[!] {msg}")
            if interactive:
                print(center_line(f"{RED_BRIGHT}[!] No manager file found at results/manager.txt!{RESET}"))
                print(center_line(f"{YELLOW_BR}[*] Run /check first to generate results/manager.txt.{RESET}"))
                wait_for_enter()
            return {"total": 0, "success": 0, "full": 0}

        accounts = dedupe_accounts_by_sp_dc(parse_accounts_from_file(input_file))
        source_label = os.path.basename(input_file)

    total = len(accounts)
    if total == 0:
        msg = f"No manager accounts found in {source_label}."
        if log_cb:
            log_cb(f"[!] {msg}")
        if interactive:
            print(center_line(f"{YELLOW_BR}[!] {msg}{RESET}"))
            wait_for_enter()
        return {"total": 0, "success": 0, "full": 0}

    if log_cb:
        log_cb(f"[*] Loaded {total} manager account(s) from {source_label}.")
    if interactive:
        print(center_line(f"{GREEN_BRIGHT}[*] Loaded {total} manager accounts from {source_label}.{RESET}") + "\n")

    links_results = []
    success_count = 0
    full_count = 0

    for idx, acc in enumerate(accounts, 1):
        r = generate_link_for_manager(idx, total, acc)
        links_results.append(r)

        if r["status"] == "SUCCESS":
            success_count += 1
            is_full = r["available_slots"] == 0
            if is_full:
                full_count += 1
            card_status = "FULL" if is_full else "MANAGER"
            slot_note = f"{r['members_count']}/{r['capacity']} (FULL)" if is_full else f"{r['available_slots']} Free Slots"

            if log_cb:
                log_cb(
                    f"[{idx}/{total}] Link: {r['invite_link']} | Address: {r['address']} | Capacity: {r['members_count']}/{r['capacity']} ({slot_note})"
                )
            if interactive:
                print_card_box(
                    title=f"[{idx}/{total}] {r['email']}",
                    lines=[
                        ("Address", r["address"]),
                        ("Capacity", f"{r['members_count']} / {r['capacity']}"),
                        ("Slots", slot_note),
                        ("Invite Link", r["invite_link"]),
                        ("Upcoming", r["upcoming_payment"]),
                    ],
                    status=card_status,
                    payment_history=r.get("payment_history", [])
                )
        else:
            if log_cb:
                log_cb(f"[{idx}/{total}] {r['email']} -> Session Expired or Inactive Plan")
            if interactive:
                print_card_box(
                    title=f"[{idx}/{total}] {r['email']}",
                    lines=[("Status", "Session Expired or Inactive Plan")],
                    status="EXPIRED"
                )

        if progress_cb:
            progress_cb(idx, total, f"{idx}/{total} processed")

    links_txt_path = os.path.join(results_dir, "links.txt")
    links_json_path = os.path.join(results_dir, "links.json")

    with open(links_txt_path, "w", encoding="utf-8") as f:
        for r in links_results:
            if r["status"] == "SUCCESS":
                f.write(f"Link: {r['invite_link']}\n")
                f.write(f"Address: {r['address']}\n")
                f.write(f"Capacity: {r['members_count']}/{r['capacity']} ({r['available_slots']} Free)\n")
                f.write("=" * 60 + "\n\n")

    if write_json:
        clean_json = [
            {
                "status": r["status"],
                "link": r["invite_link"],
                "address": r["address"],
                "members_count": r["members_count"],
                "capacity": r["capacity"],
                "available_slots": r["available_slots"],
            }
            for r in links_results
            if r["status"] == "SUCCESS"
        ]
        with open(links_json_path, "w", encoding="utf-8") as f:
            json.dump(clean_json, f, indent=2, ensure_ascii=False)

    if log_cb:
        log_cb(f"[+] Link Gen complete: {success_count}/{total} active links saved to links.txt")

    if interactive:
        print_summary_box(
            "LINK GENERATION SUMMARY",
            [
                f"  Total Managers Processed : {WHITE_BOLD}{total:<12}{RESET}",
                f"  Active Links Extracted   : {GREEN_BRIGHT}{success_count:<12}{RESET}",
                f"  Plans with 0 Free Slots  : {YELLOW_BR}{full_count:<12}{RESET}",
                f"  Results Exported To      : {CYAN_BRIGHT}results/links.txt & .json{RESET}",
            ],
            border_color=GREEN_BRIGHT,
        )
        wait_for_enter()

    return {"total": total, "success": success_count, "full": full_count}



if __name__ == "__main__":
    run_link_generator()
