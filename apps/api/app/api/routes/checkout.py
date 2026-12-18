from __future__ import annotations

import logging
from html import escape

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal, get_db
from app.models import Order, PreviewImage, PrintOrder, User
from app.schemas import (
    CheckoutRequest,
    CheckoutResponse,
    PrintCheckoutRequest,
    PrintShippingRatesRequest,
    PrintShippingRatesResponse,
)
from app.security import create_order_access_token, current_user_optional, require_csrf, verify_order_access_token
from app.services.billing import BillingService
from app.services.final_render import FinalRenderDispatcher
from app.services.print_catalog import get_print_option
from app.services.print_service import PrintService

router = APIRouter(prefix="/checkout", tags=["checkout"])
logger = logging.getLogger("dog_portrait.checkout")


def _start_paid_print_work(order_id: str, print_order_id: str) -> None:
    db = SessionLocal()
    try:
        order = db.get(Order, order_id)
        if order is not None:
            FinalRenderDispatcher().start_for_paid_order(db, order)
        print_order = db.get(PrintOrder, print_order_id)
        if print_order is not None:
            PrintService().start_paid_fulfillment(db, print_order)
    except Exception:
        logger.exception("Paid print work failed for order=%s print_order=%s", order_id, print_order_id)
    finally:
        db.close()


def _authorized_print_checkout_user_id(
    db: Session,
    *,
    order_id: str,
    user: User | None,
    session_id: str | None = None,
    access_token: str | None = None,
) -> str:
    order = db.get(Order, order_id)
    if order is None:
        raise ValueError("Order not found.")
    if user is not None and order.user_id == user.id:
        return user.id
    token_matches = verify_order_access_token(order.id, access_token)
    if not token_matches:
        raise ValueError("Authentication required.")
    if not order.user_id:
        raise ValueError("Authentication required.")
    return order.user_id


@router.post("/hd", response_model=CheckoutResponse)
def start_hd_checkout(
    request: CheckoutRequest,
    response: Response,
    db: Session = Depends(get_db),
    user: User | None = Depends(current_user_optional),
) -> CheckoutResponse:
    try:
        order = BillingService().create_hd_checkout(
            db,
            preview_image_id=request.preview_image_id,
            user_id=user.id if user else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    FinalRenderDispatcher().start_for_checkout(db, order)
    return CheckoutResponse(
        order_id=order.id,
        checkout_url=order.checkout_url or "",
        payment_status=order.payment_status,
    )


@router.get("/return")
def checkout_return(
    order_id: str = Query(...),
    session_id: str = Query(...),
    token: str = Query(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    try:
        order, _user = BillingService().complete_checkout_return(
            db,
            order_id=order_id,
            session_id=session_id,
            token=token,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    FinalRenderDispatcher().start_for_paid_order(db, order)
    response = RedirectResponse(
        f"{settings.web_base_url}/order-success/{order.id}?access_token={create_order_access_token(order.id)}",
        status_code=status.HTTP_303_SEE_OTHER,
    )
    return response


@router.get("/dev/{order_id}", response_class=HTMLResponse)
def dev_checkout_page(
    order_id: str,
    token: str = Query(...),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    try:
        order = BillingService().dev_checkout_order(db, order_id=order_id, token=token)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    safe_order_id = escape(order.id)
    safe_token = escape(token)
    complete_url = f"/api/checkout/dev/{safe_order_id}/complete"
    fail_url = f"/api/checkout/dev/{safe_order_id}/fail"
    expire_url = f"/api/checkout/dev/{safe_order_id}/expire"
    html = f"""
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Local Fake Checkout</title>
    <style>
      body {{
        box-sizing: border-box;
        margin: 0;
        min-height: 100vh;
        display: grid;
        place-items: center;
        background: #0d0807;
        color: #fff8ed;
        font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      }}
      main {{
        width: min(92vw, 560px);
        border: 1px solid #3a2922;
        border-radius: 18px;
        background: #18100e;
        padding: 28px;
        box-shadow: 0 24px 80px rgba(0, 0, 0, 0.45);
      }}
      .eyebrow {{
        color: #d8ad48;
        font-size: 0.8rem;
        font-weight: 800;
        letter-spacing: 0.08em;
        text-transform: uppercase;
      }}
      h1 {{
        margin: 10px 0 8px;
        font-size: clamp(2rem, 8vw, 3.8rem);
        line-height: 0.95;
      }}
      p {{
        color: #d8cabb;
        line-height: 1.5;
      }}
      label {{
        display: grid;
        gap: 8px;
        color: #d8cabb;
        font-weight: 700;
        margin: 22px 0 14px;
      }}
      input {{
        border: 1px solid #3a2922;
        border-radius: 12px;
        background: #0f0a09;
        color: #fff8ed;
        font: inherit;
        padding: 14px 16px;
      }}
      .actions {{
        display: grid;
        gap: 10px;
        margin-top: 18px;
      }}
      button, a {{
        border: 0;
        border-radius: 999px;
        padding: 14px 18px;
        font: inherit;
        font-weight: 900;
        text-align: center;
        text-decoration: none;
      }}
      button {{
        background: #d8ad48;
        color: #0d0807;
        cursor: pointer;
      }}
      a {{
        border: 1px solid #3a2922;
        color: #fff8ed;
      }}
      code {{
        color: #d8ad48;
      }}
    </style>
  </head>
  <body>
    <main>
      <p class="eyebrow">Development only</p>
      <h1>Fake Stripe Checkout</h1>
      <p>
        Order <code>{safe_order_id}</code> is pending. Use this local page to test the same app states
        Stripe would trigger without creating a real Stripe Checkout Session.
      </p>
      <form action="{complete_url}" method="get">
        <input type="hidden" name="token" value="{safe_token}">
        <label>
          Checkout email
          <input name="email" type="email" value="reviewer@example.com" autocomplete="email" required>
        </label>
        <div class="actions">
          <button type="submit" name="outcome" value="paid">Complete payment</button>
          <button type="submit" name="outcome" value="promo">Complete with 100% promo</button>
          <button type="submit" formaction="{fail_url}">Simulate failed payment</button>
          <button type="submit" formaction="{expire_url}">Simulate expired checkout</button>
        </div>
      </form>
    </main>
  </body>
</html>
"""
    return HTMLResponse(html)


@router.get("/dev/{order_id}/complete")
def complete_dev_checkout(
    order_id: str,
    token: str = Query(...),
    email: str = Query("reviewer@example.com"),
    outcome: str = Query("paid"),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    try:
        order, _user = BillingService().complete_dev_checkout(
            db,
            order_id=order_id,
            token=token,
            email=email,
            outcome=outcome,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    FinalRenderDispatcher().start_for_paid_order(db, order)
    response = RedirectResponse(
        f"/order-success/{order.id}?access_token={create_order_access_token(order.id)}",
        status_code=status.HTTP_303_SEE_OTHER,
    )
    return response


@router.get("/dev/{order_id}/fail")
def fail_dev_checkout(
    order_id: str,
    token: str = Query(...),
    email: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    try:
        BillingService().fail_dev_checkout(db, order_id=order_id, token=token, email=email)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    response = RedirectResponse(f"/?checkout=dev_failed&order_id={order_id}", status_code=status.HTTP_303_SEE_OTHER)
    return response


@router.get("/dev/{order_id}/expire")
def expire_dev_checkout(
    order_id: str,
    token: str = Query(...),
    email: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    try:
        BillingService().fail_dev_checkout(db, order_id=order_id, token=token, email=email)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    response = RedirectResponse(f"/?checkout=dev_expired&order_id={order_id}", status_code=status.HTTP_303_SEE_OTHER)
    return response


@router.get("/dev/print/{print_order_id}", response_class=HTMLResponse)
def dev_print_checkout_page(
    print_order_id: str,
    token: str = Query(...),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    try:
        print_order = BillingService().dev_print_checkout_order(db, print_order_id=print_order_id, token=token)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    safe_print_order_id = escape(print_order.id)
    safe_token = escape(token)
    complete_url = f"/api/checkout/dev/print/{safe_print_order_id}/complete"
    fail_url = f"/api/checkout/dev/print/{safe_print_order_id}/fail"
    recipient = print_order.recipient_json or {}
    address = recipient.get("address") if isinstance(recipient.get("address"), dict) else {}
    has_recipient = bool(recipient.get("email") and recipient.get("name") and address.get("line1"))
    if has_recipient:
        safe_email = escape(str(recipient.get("email") or ""))
        safe_name = escape(str(recipient.get("name") or ""))
        safe_line1 = escape(str(address.get("line1") or ""))
        safe_line2 = escape(str(address.get("line2") or ""))
        safe_city = escape(str(address.get("city") or ""))
        safe_state = escape(str(address.get("state") or ""))
        safe_postal_code = escape(str(address.get("postal_code") or ""))
        safe_country = escape(str(address.get("country") or "US"))
        safe_phone = escape(str(recipient.get("phone") or ""))
        recipient_fields_html = f"""
        <div class="recipient-summary">
          <strong>Ship to</strong>
          <span>{safe_name}</span>
          <span>{safe_line1}, {safe_city}, {safe_state} {safe_postal_code}</span>
          <span>{safe_email}</span>
        </div>
        <input type="hidden" name="email" value="{safe_email}">
        <input type="hidden" name="name" value="{safe_name}">
        <input type="hidden" name="line1" value="{safe_line1}">
        <input type="hidden" name="line2" value="{safe_line2}">
        <input type="hidden" name="city" value="{safe_city}">
        <input type="hidden" name="state" value="{safe_state}">
        <input type="hidden" name="postal_code" value="{safe_postal_code}">
        <input type="hidden" name="country" value="{safe_country}">
        <input type="hidden" name="phone" value="{safe_phone}">
"""
    else:
        recipient_fields_html = """
        <div class="fields">
          <label>Email<input name="email" type="email" value="reviewer@example.com" required></label>
          <label>Name<input name="name" value="Dev Customer" required></label>
          <label>Address 1<input name="line1" value="1 Main St" required></label>
          <label>Address 2<input name="line2" value=""></label>
          <label>City<input name="city" value="Austin" required></label>
          <label>State<input name="state" value="TX" required></label>
          <label>Postal code<input name="postal_code" value="78701" required></label>
          <label>Country<input name="country" value="US" required></label>
          <label>Phone<input name="phone" value="555-0100"></label>
        </div>
"""
    html = f"""
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Local Fake Print Checkout</title>
    <style>
      body {{
        box-sizing: border-box;
        margin: 0;
        min-height: 100vh;
        display: grid;
        place-items: center;
        background: #0d0807;
        color: #fff8ed;
        font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
        padding: 18px;
      }}
      *, *::before, *::after {{
        box-sizing: inherit;
      }}
      main {{
        width: min(100%, 640px);
        border: 1px solid #3a2922;
        border-radius: 18px;
        background: #18100e;
        padding: clamp(18px, 5vw, 28px);
        box-shadow: 0 24px 80px rgba(0, 0, 0, 0.45);
      }}
      h1 {{
        font-size: clamp(2rem, 10vw, 3.2rem);
        line-height: 0.95;
        margin: 0 0 22px;
      }}
      .hint {{
        border: 1px solid #3a2922;
        border-radius: 12px;
        color: #d8cabb;
        line-height: 1.45;
        margin: 0 0 18px;
        padding: 12px 14px;
      }}
      .fields {{
        display: grid;
        gap: 12px;
        grid-template-columns: repeat(2, minmax(0, 1fr));
      }}
      .recipient-summary {{
        border: 1px solid #3a2922;
        border-radius: 12px;
        color: #d8cabb;
        display: grid;
        gap: 4px;
        line-height: 1.4;
        padding: 12px 14px;
      }}
      .recipient-summary strong {{
        color: #fff8ed;
      }}
      label {{
        display: grid;
        gap: 8px;
        color: #d8cabb;
        font-weight: 700;
      }}
      input {{
        width: 100%;
        min-width: 0;
        border: 1px solid #3a2922;
        border-radius: 12px;
        background: #0f0a09;
        color: #fff8ed;
        font: inherit;
        padding: 14px 16px;
      }}
      .actions {{
        display: grid;
        gap: 10px;
        margin-top: 18px;
      }}
      button {{
        border: 0;
        border-radius: 999px;
        padding: 14px 18px;
        font: inherit;
        font-weight: 900;
        background: #d8ad48;
        color: #0d0807;
        cursor: pointer;
      }}
      button:disabled {{
        cursor: wait;
        opacity: 0.7;
      }}
      .submit-status {{
        min-height: 1.4em;
        margin: 12px 0 0;
        color: #d8cabb;
      }}
      @media (max-width: 700px) {{
        body {{
          align-items: start;
          place-items: start center;
        }}
        .fields {{
          grid-template-columns: 1fr;
        }}
        button {{
          min-height: 54px;
          width: 100%;
        }}
      }}
    </style>
  </head>
  <body>
    <main>
      <h1>Fake Print Checkout</h1>
      <p class="hint">
        Local test checkout. After payment, the app paints the clean HD file, creates a Printful draft
        for review, and keeps this order page updated.
      </p>
      <form action="{complete_url}" method="get">
        <input type="hidden" name="token" value="{safe_token}">
        {recipient_fields_html}
        <div class="actions">
          <button type="submit">Complete payment</button>
          <button type="submit" formaction="{fail_url}">Simulate failed payment</button>
        </div>
        <p class="submit-status" aria-live="polite"></p>
      </form>
    </main>
    <script>
      const form = document.querySelector('form');
      const status = document.querySelector('.submit-status');
      form.addEventListener('submit', (event) => {{
        if (!form.checkValidity()) {{
          return;
        }}
        for (const button of form.querySelectorAll('button')) {{
          button.disabled = true;
        }}
        status.textContent = 'Processing local checkout...';
      }});
    </script>
  </body>
</html>
"""
    return HTMLResponse(html)


@router.get("/dev/print/{print_order_id}/complete")
def complete_dev_print_checkout(
    print_order_id: str,
    background_tasks: BackgroundTasks,
    token: str = Query(...),
    email: str = Query("reviewer@example.com"),
    name: str = Query("Dev Customer"),
    line1: str = Query("1 Main St"),
    line2: str = Query(""),
    city: str = Query("Austin"),
    state: str = Query("TX"),
    postal_code: str = Query("78701"),
    country: str = Query("US"),
    phone: str = Query("555-0100"),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    recipient = {
        "name": name,
        "email": email,
        "phone": phone,
        "address": {
            "line1": line1,
            "line2": line2,
            "city": city,
            "state": state,
            "postal_code": postal_code,
            "country": country,
        },
    }
    try:
        order, print_order = BillingService().complete_dev_print_checkout(
            db,
            print_order_id=print_order_id,
            token=token,
            email=email,
            recipient=recipient,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    background_tasks.add_task(_start_paid_print_work, order.id, print_order.id)
    response = RedirectResponse(
        f"/order-success/{order.id}?print_order_id={print_order.id}&access_token={create_order_access_token(order.id)}",
        status_code=status.HTTP_303_SEE_OTHER,
    )
    return response


@router.get("/dev/print/{print_order_id}/fail")
def fail_dev_print_checkout(
    print_order_id: str,
    token: str = Query(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    try:
        print_order = BillingService().fail_dev_print_checkout(db, print_order_id=print_order_id, token=token)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    response = RedirectResponse(
        f"/order-success/{print_order.order_id}?print_checkout=dev_failed&access_token={create_order_access_token(print_order.order_id)}",
        status_code=status.HTTP_303_SEE_OTHER,
    )
    return response


@router.get("/print/return")
def print_checkout_return(
    background_tasks: BackgroundTasks,
    order_id: str = Query(...),
    print_order_id: str = Query(...),
    session_id: str = Query(...),
    token: str = Query(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    try:
        order, print_order = BillingService().complete_print_checkout_return(
            db,
            order_id=order_id,
            print_order_id=print_order_id,
            session_id=session_id,
            token=token,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    background_tasks.add_task(_start_paid_print_work, order.id, print_order.id)
    response = RedirectResponse(
        f"{settings.web_base_url}/order-success/{order.id}?print_order_id={print_order.id}&access_token={create_order_access_token(order.id)}",
        status_code=status.HTTP_303_SEE_OTHER,
    )
    return response


@router.post("/print", response_model=CheckoutResponse)
def start_print_checkout(
    request: PrintCheckoutRequest,
    _csrf: None = Depends(require_csrf),
    db: Session = Depends(get_db),
    user: User | None = Depends(current_user_optional),
) -> CheckoutResponse:
    try:
        recipient = request.recipient.model_dump() if request.recipient else None
        shipping_rate_id = request.shipping_rate.id if request.shipping_rate else None
        if request.preview_image_id:
            print_order = BillingService().create_print_package_checkout(
                db,
                preview_image_id=request.preview_image_id,
                user_id=user.id if user else None,
                sku=request.sku,
                recipient=recipient,
                shipping_rate_id=shipping_rate_id,
            )
            FinalRenderDispatcher().start_for_checkout(db, print_order.order)
        else:
            authorized_user_id = _authorized_print_checkout_user_id(
                db,
                order_id=request.order_id or "",
                user=user,
                session_id=request.session_id,
                access_token=request.access_token,
            )
            print_order = BillingService().create_print_checkout(
                db,
                order_id=request.order_id or "",
                user_id=authorized_user_id,
                sku=request.sku,
                recipient=recipient,
                shipping_rate_id=shipping_rate_id,
            )
    except (RuntimeError, ValueError) as exc:
        message = str(exc)
        if "authentication required" in message.lower():
            status_code = status.HTTP_401_UNAUTHORIZED
        else:
            status_code = status.HTTP_404_NOT_FOUND if "not found" in message.lower() else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    if print_order.payment_status == "paid":
        FinalRenderDispatcher().start_for_paid_order(db, print_order.order)
        PrintService().start_paid_fulfillment(db, print_order)
    return CheckoutResponse(
        order_id=print_order.order_id,
        checkout_url=print_order.checkout_url or "",
        payment_status=print_order.payment_status,
        print_order_id=print_order.id,
    )


@router.post("/print/shipping-rates", response_model=PrintShippingRatesResponse)
def print_shipping_rates(
    request: PrintShippingRatesRequest,
    _csrf: None = Depends(require_csrf),
    db: Session = Depends(get_db),
    user: User | None = Depends(current_user_optional),
) -> PrintShippingRatesResponse:
    try:
        option = get_print_option(request.sku)
        if request.preview_image_id:
            preview = db.get(PreviewImage, request.preview_image_id)
            if preview is None:
                raise ValueError("Preview image not found.")
            if preview.render_status != "ready":
                raise ValueError("Preview image is not ready yet.")
        else:
            _authorized_print_checkout_user_id(
                db,
                order_id=request.order_id or "",
                user=user,
                session_id=request.session_id,
                access_token=request.access_token,
            )
            order = db.get(Order, request.order_id or "")
            if order is None:
                raise ValueError("Order not found.")
            if not PrintService().visible_options_for_order(order):
                raise ValueError("The HD portrait must be ready before ordering a print.")
        rates = PrintService().shipping_rates_for_option(
            option=option,
            recipient=request.recipient.model_dump(),
        )
    except (RuntimeError, ValueError) as exc:
        message = str(exc)
        if "authentication required" in message.lower():
            status_code = status.HTTP_401_UNAUTHORIZED
        else:
            status_code = status.HTTP_404_NOT_FOUND if "not found" in message.lower() else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    return PrintShippingRatesResponse(rates=rates)
