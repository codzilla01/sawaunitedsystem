"""Regression tests for business-rule and scoping defects found in the MVP."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from app.database import get_db
from app.main import app
from app.models import CarMaintenanceBlock, FoodOrder, FoodOrderLine


def _db_session():
    generator = app.dependency_overrides[get_db]()
    return generator, next(generator)


def _create_car(auth, registration_no="س و أ 900"):
    response = auth.post("/api/v1/cars", json={
        "registration_no": registration_no, "make": "Toyota", "model": "Corolla",
        "country_code": "EG", "city": "القاهرة", "daily_rate": "1000", "currency": "EGP",
    })
    assert response.status_code == 201, response.text
    return response.json()


def _create_product(auth, sku=("SKU-" + uuid4().hex[:8]), stock="10"):
    response = auth.post("/api/v1/food/products", json={
        "sku": sku, "name": "صنف اختبار", "stock_quantity": stock, "currency": "EGP",
    })
    assert response.status_code == 201, response.text
    return response.json()


def _stock_of(auth, product_id):
    row = next(x for x in auth.get("/api/v1/food/products").json() if x["id"] == product_id)
    return Decimal(str(row["stock_quantity"]))


def test_food_order_rejects_duplicate_product_lines(auth, party):
    product = _create_product(auth)
    response = auth.post("/api/v1/food/orders", json={
        "business_model": "direct", "customer_party_id": party["id"], "country_code": "EG",
        "currency": "EGP",
        "lines": [
            {"product_id": product["id"], "quantity": "6", "unit_price": "10"},
            {"product_id": product["id"], "quantity": "6", "unit_price": "10"},
        ],
    })
    assert response.status_code == 422, response.text
    assert _stock_of(auth, product["id"]) == Decimal("10.000")


def test_fulfilment_aggregates_legacy_duplicate_lines_without_overselling(auth, party):
    product = _create_product(auth, stock="10")
    generator, db = _db_session()
    try:
        over = FoodOrder(order_no=f"SF-LEGACY-{uuid4().hex[:6]}", business_model="direct",
                         customer_party_id=party["id"], country_code="EG", currency="EGP",
                         goods_total=Decimal("72"), commission_rate=Decimal("0"),
                         commission_amount=Decimal("0"), status="draft")
        ok = FoodOrder(order_no=f"SF-LEGACY-{uuid4().hex[:6]}", business_model="direct",
                       customer_party_id=party["id"], country_code="EG", currency="EGP",
                       goods_total=Decimal("36"), commission_rate=Decimal("0"),
                       commission_amount=Decimal("0"), status="draft")
        db.add_all([over, ok]); db.flush()
        for order, quantities in ((over, ("6", "6")), (ok, ("3",))):
            for quantity in quantities:
                db.add(FoodOrderLine(order_id=order.id, product_id=product["id"],
                                     quantity=Decimal(quantity), unit_price=Decimal("6")))
        db.commit()
        over_id, ok_id = over.id, ok.id
    finally:
        db.close()
        try:
            next(generator)
        except StopIteration:
            pass

    refused = auth.post(f"/api/v1/food/orders/{over_id}/fulfill")
    assert refused.status_code == 409, refused.text
    assert _stock_of(auth, product["id"]) == Decimal("10.000")

    accepted = auth.post(f"/api/v1/food/orders/{ok_id}/fulfill")
    assert accepted.status_code == 200, accepted.text
    assert _stock_of(auth, product["id"]) == Decimal("7.000")


def test_food_order_validates_products_and_currency(auth, party):
    product = _create_product(auth)
    missing = auth.post("/api/v1/food/orders", json={
        "business_model": "direct", "customer_party_id": party["id"], "country_code": "EG",
        "currency": "EGP", "lines": [{"product_id": "missing-product", "quantity": "1", "unit_price": "1"}],
    })
    assert missing.status_code == 404, missing.text
    wrong_currency = auth.post("/api/v1/food/orders", json={
        "business_model": "direct", "customer_party_id": party["id"], "country_code": "EG",
        "currency": "MAD", "lines": [{"product_id": product["id"], "quantity": "1", "unit_price": "1"}],
    })
    assert wrong_currency.status_code == 422, wrong_currency.text


def test_payment_must_match_contract_unit_and_currency(auth, party):
    real_estate_contract = auth.post("/api/v1/contracts", json={
        "contract_no": f"SAWA-RE-{uuid4().hex[:6]}", "title": "عقد عقاري",
        "business_unit_code": "REAL_ESTATE", "country_code": "EG", "party_id": party["id"],
        "contract_type": "service", "currency": "EGP", "total_value": "1000",
    })
    assert real_estate_contract.status_code == 201, real_estate_contract.text
    contract_id = real_estate_contract.json()["id"]

    cross_unit = auth.post("/api/v1/finance/payments", json={
        "direction": "receipt", "party_id": party["id"], "contract_id": contract_id,
        "business_unit_code": "SAWA_FOOD", "country_code": "EG", "amount": "10", "currency": "EGP",
    })
    assert cross_unit.status_code == 422, cross_unit.text

    wrong_currency = auth.post("/api/v1/finance/payments", json={
        "direction": "receipt", "party_id": party["id"], "contract_id": contract_id,
        "business_unit_code": "REAL_ESTATE", "country_code": "EG", "amount": "10", "currency": "MAD",
    })
    assert wrong_currency.status_code == 422, wrong_currency.text

    valid = auth.post("/api/v1/finance/payments", json={
        "direction": "receipt", "party_id": party["id"], "contract_id": contract_id,
        "business_unit_code": "REAL_ESTATE", "country_code": "EG", "amount": "10", "currency": "egp",
    })
    assert valid.status_code == 201, valid.text
    assert valid.json()["currency"] == "EGP"


def test_reservation_requires_existing_party(auth):
    project = auth.post("/api/v1/real-estate/projects", json={
        "name": "مشروع تحقق", "country_code": "EG", "city": "القاهرة",
    })
    assert project.status_code == 201, project.text
    unit = auth.post(f"/api/v1/real-estate/projects/{project.json()['id']}/units", json={
        "unit_code": "V-1", "price": "100000", "currency": "EGP",
    })
    assert unit.status_code == 201, unit.text
    start = datetime.now(timezone.utc) + timedelta(days=1)
    response = auth.post("/api/v1/real-estate/reservations", json={
        "unit_id": unit.json()["id"], "party_id": "missing-party",
        "start_at": start.isoformat(), "expires_at": (start + timedelta(days=1)).isoformat(),
        "currency": "EGP",
    })
    assert response.status_code == 404, response.text


def test_maintenance_cannot_overlap_existing_booking(auth, party):
    car = _create_car(auth)
    start = datetime.now(timezone.utc) + timedelta(days=4)
    end = start + timedelta(days=2)
    booking = auth.post("/api/v1/cars/bookings", json={
        "car_id": car["id"], "party_id": party["id"], "start_at": start.isoformat(),
        "end_at": end.isoformat(), "currency": "EGP", "total_amount": "2000",
    })
    assert booking.status_code == 201, booking.text
    maintenance = auth.post("/api/v1/cars/maintenance", json={
        "car_id": car["id"], "start_at": (start + timedelta(hours=1)).isoformat(),
        "end_at": (start + timedelta(days=1)).isoformat(), "reason": "صيانة طارئة",
    })
    assert maintenance.status_code == 409, maintenance.text


def test_booking_confirmation_rechecks_maintenance(auth, party):
    car = _create_car(auth, registration_no="س و أ 901")
    start = datetime.now(timezone.utc) + timedelta(days=6)
    end = start + timedelta(days=2)
    booking = auth.post("/api/v1/cars/bookings", json={
        "car_id": car["id"], "party_id": party["id"], "start_at": start.isoformat(),
        "end_at": end.isoformat(), "currency": "EGP", "total_amount": "2000",
    })
    assert booking.status_code == 201, booking.text
    # Simulate a maintenance block inserted after the pending booking was created.
    generator, db = _db_session()
    try:
        db.add(CarMaintenanceBlock(car_id=car["id"], start_at=start, end_at=end, reason="صيانة"))
        db.commit()
    finally:
        db.close()
        try:
            next(generator)
        except StopIteration:
            pass
    confirm = auth.post(f"/api/v1/cars/bookings/{booking.json()['id']}/confirm")
    assert confirm.status_code == 409, confirm.text


def test_dashboard_scopes_group_kpis_for_restricted_users(auth):
    linked = auth.post("/api/v1/parties", json={
        "display_name": "عميل مرتبط", "country_code": "EG", "business_unit_codes": ["REAL_ESTATE"],
    })
    assert linked.status_code == 201, linked.text
    unlinked = auth.post("/api/v1/parties", json={"display_name": "عميل غير مرتبط", "country_code": "EG"})
    assert unlinked.status_code == 201, unlinked.text
    assert _create_product(auth).get("id")
    _create_car(auth, registration_no="س و أ 902")
    for unit_code in ("REAL_ESTATE", "SAWA_FOOD"):
        task = auth.post("/api/v1/tasks", json={"title": f"مهمة {unit_code}", "business_unit_code": unit_code})
        assert task.status_code == 201, task.text

    created = auth.post("/api/v1/users", json={
        "email": f"scope-{uuid4().hex[:8]}@test.local", "full_name": "Scoped Sales",
        "password": "Scoped-test-password-123!", "role": "sales",
        "business_unit_codes": ["REAL_ESTATE"],
    })
    assert created.status_code == 201, created.text
    login = auth.post("/api/v1/auth/login", json={
        "email": created.json()["email"], "password": "Scoped-test-password-123!",
    })
    assert login.status_code == 200, login.text

    dashboard = auth.get("/api/v1/dashboard")
    assert dashboard.status_code == 200, dashboard.text
    payload = dashboard.json()
    assert [unit["code"] for unit in payload["business_units"]] == ["REAL_ESTATE"]
    assert payload["parties"] == 1
    assert payload["food_products"] == 0
    assert payload["active_cars"] == 0
    assert payload["open_tasks"] == 1


def test_audit_log_limit_is_clamped(auth):
    assert auth.get("/api/v1/audit-logs?limit=-5").status_code == 200
    assert len(auth.get("/api/v1/audit-logs?limit=-5").json()) == 1
    assert auth.get("/api/v1/audit-logs?limit=100000").status_code == 200


def test_contract_opportunity_must_match_unit_and_party(auth, party):
    other_party = auth.post("/api/v1/parties", json={
        "display_name": "طرف فرصة", "country_code": "EG", "business_unit_codes": ["REAL_ESTATE"],
    })
    assert other_party.status_code == 201, other_party.text
    opportunity = auth.post("/api/v1/opportunities", json={
        "party_id": other_party.json()["id"], "business_unit_code": "REAL_ESTATE",
        "country_code": "EG", "title": "فرصة", "currency": "EGP",
    })
    assert opportunity.status_code == 201, opportunity.text
    response = auth.post("/api/v1/contracts", json={
        "contract_no": f"SAWA-OPP-{uuid4().hex[:6]}", "title": "عقد مرتبط بفرصة أخرى",
        "business_unit_code": "REAL_ESTATE", "country_code": "EG", "party_id": party["id"],
        "opportunity_id": opportunity.json()["id"], "contract_type": "service",
        "currency": "EGP", "total_value": "10",
    })
    assert response.status_code == 422, response.text


def test_booking_currencies_must_match_the_asset_currency(auth, party):
    car = _create_car(auth, registration_no="س و أ 903")
    start = datetime.now(timezone.utc) + timedelta(days=8)
    car_booking = auth.post("/api/v1/cars/bookings", json={
        "car_id": car["id"], "party_id": party["id"], "start_at": start.isoformat(),
        "end_at": (start + timedelta(days=1)).isoformat(), "currency": "MAD", "total_amount": "200",
    })
    assert car_booking.status_code == 422, car_booking.text

    project = auth.post("/api/v1/real-estate/projects", json={
        "name": "مشروع عملات", "country_code": "EG", "city": "القاهرة",
    })
    assert project.status_code == 201, project.text
    unit = auth.post(f"/api/v1/real-estate/projects/{project.json()['id']}/units", json={
        "unit_code": "CUR-1", "price": "100000", "currency": "EGP",
    })
    assert unit.status_code == 201, unit.text
    reservation = auth.post("/api/v1/real-estate/reservations", json={
        "unit_id": unit.json()["id"], "party_id": party["id"], "start_at": start.isoformat(),
        "expires_at": (start + timedelta(days=1)).isoformat(), "currency": "MAD",
    })
    assert reservation.status_code == 422, reservation.text


def test_unknown_country_is_rejected_as_validation_error(auth, party):
    contract = auth.post("/api/v1/contracts", json={
        "contract_no": f"SAWA-ZZ-{uuid4().hex[:6]}", "title": "دولة غير معروفة",
        "business_unit_code": "REAL_ESTATE", "country_code": "ZZ", "party_id": party["id"],
        "contract_type": "service", "currency": "EGP", "total_value": "10",
    })
    assert contract.status_code == 422, contract.text
    car = auth.post("/api/v1/cars", json={
        "registration_no": "س و أ 904", "make": "Toyota", "model": "Corolla",
        "country_code": "ZZ", "city": "القاهرة", "daily_rate": "100", "currency": "EGP",
    })
    assert car.status_code == 422, car.text


def test_viewer_role_is_read_only(auth):
    created = auth.post("/api/v1/users", json={
        "email": f"viewer-{uuid4().hex[:8]}@test.local", "full_name": "Viewer User",
        "password": "Viewer-test-password-123!", "role": "viewer",
        "business_unit_codes": ["REAL_ESTATE"],
    })
    assert created.status_code == 201, created.text
    login = auth.post("/api/v1/auth/login", json={
        "email": created.json()["email"], "password": "Viewer-test-password-123!",
    })
    assert login.status_code == 200, login.text
    assert auth.get("/api/v1/parties").status_code == 200
    assert auth.get("/api/v1/real-estate/projects").status_code == 200
    write = auth.post("/api/v1/parties", json={
        "display_name": "محاولة كتابة", "country_code": "EG", "business_unit_codes": ["REAL_ESTATE"],
    })
    assert write.status_code == 403, write.text
