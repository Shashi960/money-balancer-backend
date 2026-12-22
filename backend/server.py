# backend/server.py
from fastapi import FastAPI, APIRouter, HTTPException, Depends, Request, Query
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import ReturnDocument
import os
import re
import hashlib
import logging
from pathlib import Path
from pydantic import BaseModel, Field, ConfigDict
from typing import List, Optional, Dict, Any
import uuid
from datetime import datetime, timezone, timedelta

try:
    from backend.auth import get_current_user, verify_password, get_password_hash, router as auth_router
except ImportError:
    from auth import get_current_user, verify_password, get_password_hash, router as auth_router

ROOT_DIR = Path(__file__).parent
# load_dotenv(ROOT_DIR / ".env")   # disable for Render

# Indian Standard Time (UTC+5:30) for accurate daily/weekly/monthly boundaries
IST = timezone(timedelta(hours=5, minutes=30))

# Configuration from .env (safe defaults)
MONGO_URI = os.getenv("MONGO_URI", "mongodb://127.0.0.1:27017")
DB_NAME = os.getenv("DB_NAME", "money_balancer")
CORS_ORIGINS_STR = os.getenv("CORS_ORIGINS", "*")

# Prepare CORS origins list
if CORS_ORIGINS_STR.strip() == "*" or CORS_ORIGINS_STR.strip() == "":
    CORS_ORIGINS = ["*"]
else:
    CORS_ORIGINS = [o.strip() for o in CORS_ORIGINS_STR.split(",") if o.strip()]

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

# MongoDB client will be created on startup
client: Optional[AsyncIOMotorClient] = None
db = None

app = FastAPI(title="Money Balancer API")

# Router with /api prefix
api_router = APIRouter(prefix="/api")


# ---------- Models ----------
class Expense(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    title: str
    amount: float
    date: str  # store as "YYYY-MM-DD" string (UI selected date)
    category: str
    payment_mode: Optional[str] = "UPI"
    notes: Optional[str] = ""
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    user_email: Optional[str] = None

class ExpenseCreate(BaseModel):
    title: str
    amount: float
    date: str
    category: str
    payment_mode: Optional[str] = "UPI"
    notes: Optional[str] = ""

class DebtPayment(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    amount: float
    date: str  # "YYYY-MM-DD"
    notes: Optional[str] = ""
    timestamp: Optional[datetime] = Field(default_factory=lambda: datetime.now(timezone.utc))

class DebtPaymentCreate(BaseModel):
    amount: float
    date: str
    notes: Optional[str] = ""

class Debt(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    amount: float
    original_amount: Optional[float] = None
    reason: str
    date: str
    status: str  # "pending" or "paid"
    debt_type: str  # "gave" or "owe"
    payments: Optional[List[DebtPayment]] = Field(default_factory=list)
    timestamp: Optional[datetime] = Field(default_factory=lambda: datetime.now(timezone.utc))
    user_email: Optional[str] = None

class DebtCreate(BaseModel):
    name: str
    amount: float
    reason: str
    date: str
    status: str = "pending"
    debt_type: str

class DebtUpdate(BaseModel):
    status: Optional[str] = None
    name: Optional[str] = None
    amount: Optional[float] = None
    original_amount: Optional[float] = None
    reason: Optional[str] = None
    date: Optional[str] = None
    debt_type: Optional[str] = None
    payments: Optional[List[DebtPayment]] = None

class Limit(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = "limit_settings"
    weekly_limit: float
    monthly_limit: float
    reminder_enabled: Optional[bool] = True
    reminder_time: Optional[str] = "21:00"

class LimitCreate(BaseModel):
    weekly_limit: float
    monthly_limit: float
    reminder_enabled: Optional[bool] = True
    reminder_time: Optional[str] = "21:00"

class Summary(BaseModel):
    total_today: float
    total_week: float
    total_month: float
    weekly_limit: float
    monthly_limit: float
    remaining_week: float
    remaining_month: float
    money_gave: float
    money_owe: float
    weekly_warning: str  # "none", "yellow", "red"
    monthly_warning: str  # "none", "yellow", "red"

class MonthlyBreakdownItem(BaseModel):
    month: str  # "YYYY-MM"
    total: float
    count: int
    top_category: str
    categories: Dict[str, float]


class SavingsGoal(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    target_amount: float
    emoji: Optional[str] = "🎯"
    notes: Optional[str] = ""
    created_at: Optional[datetime] = Field(default_factory=lambda: datetime.now(timezone.utc))
    user_email: Optional[str] = None


class SavingsGoalCreate(BaseModel):
    secret_code: str
    name: str
    target_amount: float
    emoji: Optional[str] = "🎯"
    notes: Optional[str] = ""


class SavingsGoalUpdate(BaseModel):
    secret_code: str
    name: Optional[str] = None
    target_amount: Optional[float] = None
    emoji: Optional[str] = None
    notes: Optional[str] = None


class SavingsTransaction(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    tx_type: str  # "add" or "deduct"
    mode: Optional[str] = "online"  # "cash" or "online"
    amount: float
    date: str  # "YYYY-MM-DD"
    notes: Optional[str] = ""
    goal_id: Optional[str] = None
    goal_name: Optional[str] = None
    balance_after: float = 0.0
    timestamp: Optional[datetime] = Field(default_factory=lambda: datetime.now(timezone.utc))
    user_email: Optional[str] = None


class SavingsTransactionCreate(BaseModel):
    secret_code: str
    tx_type: str  # "add" or "deduct"
    mode: Optional[str] = "online"  # "cash" or "online"
    amount: float
    date: str
    notes: Optional[str] = ""
    goal_id: Optional[str] = None


class SavingsTransactionUpdate(BaseModel):
    secret_code: str
    tx_type: Optional[str] = None
    mode: Optional[str] = None
    amount: Optional[float] = None
    date: Optional[str] = None
    notes: Optional[str] = None
    goal_id: Optional[str] = ""  # "" means leave unchanged? Let's allow explicit null or ""


class SavingsCodeVerify(BaseModel):
    secret_code: str


class SavingsCodeSetup(BaseModel):
    secret_code: str
    current_secret_code: Optional[str] = None
    account_password: Optional[str] = None


class NoSpendDayCreate(BaseModel):
    date: str  # "YYYY-MM-DD"


class CustomCategoryCreate(BaseModel):
    name: str
    emoji: Optional[str] = "🏷️"
    color: Optional[str] = "#667eea"


class CustomCategory(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    emoji: Optional[str] = "🏷️"
    color: Optional[str] = "#667eea"
    user_email: Optional[str] = None
    created_at: Optional[datetime] = Field(default_factory=lambda: datetime.now(timezone.utc))


class FinanceNote(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    title: str
    content: Optional[str] = ""
    amount: Optional[float] = None
    tag: Optional[str] = "General"
    date: Optional[str] = ""
    pinned: Optional[bool] = False
    timestamp: Optional[datetime] = Field(default_factory=lambda: datetime.now(timezone.utc))
    user_email: Optional[str] = None


class FinanceNoteCreate(BaseModel):
    title: str
    content: Optional[str] = ""
    amount: Optional[float] = None
    tag: Optional[str] = "General"
    date: Optional[str] = ""
    pinned: Optional[bool] = False


class FinanceNoteUpdate(BaseModel):
    title: Optional[str] = None
    content: Optional[str] = None
    amount: Optional[float] = None
    clear_amount: Optional[bool] = False
    tag: Optional[str] = None
    date: Optional[str] = None
    pinned: Optional[bool] = None


# ---------- Startup / Shutdown ----------
@app.on_event("startup")
async def startup_db_client():
    global client, db
    logger.info("Connecting to MongoDB...")
    client = AsyncIOMotorClient(MONGO_URI)
    db = client[DB_NAME]
    app.state.db = db  # Store db in app state for dependencies
    try:
        await db.expenses.create_index("id", unique=True)
        await db.debts.create_index("id", unique=True)
        await db.limits.create_index("id", unique=True)
        await db.savings_transactions.create_index("id", unique=True)
        await db.savings_goals.create_index("id", unique=True)
        await db.categories.create_index("id", unique=True)
        await db.notes.create_index("id", unique=True)
    except Exception as e:
        logger.info("Index creation skipped or failed: %s", e)
    
    # Create default user if not exists
    try:
        try:
            from backend.auth import get_password_hash
        except ImportError:
            from auth import get_password_hash
        
        users_col = db.users
        existing = await users_col.find_one({"email": "shashi789"})
        if not existing:
            hashed = get_password_hash("8050563255")
            await users_col.insert_one({
                "email": "shashi789",
                "password": hashed,
                "full_name": "Shashi"
            })
            logger.info("Created default user shashi789")

        existing_shashi68 = await users_col.find_one({"email": "Shashi68"})
        if not existing_shashi68:
            hashed_68 = get_password_hash("Shashi474232")
            await users_col.insert_one({
                "email": "Shashi68",
                "password": hashed_68,
                "full_name": "Shashi"
            })
            logger.info("Created default user Shashi68")
    except Exception as user_e:
        logger.error("Failed to create default user on startup: %s", user_e)
        
    logger.info("Connected to MongoDB: %s (db=%s)", MONGO_URI.split("@")[-1], DB_NAME)

@app.on_event("shutdown")
async def shutdown_db_client():
    global client
    if client:
        client.close()
        logger.info("MongoDB connection closed.")


# ---------- User Data Isolation Helpers ----------
# Un-owned legacy records created prior to multi-user auth belong strictly to the original accounts
LEGACY_OWNER_ACCOUNTS = {"shashi789", "shashi68"}


def _is_legacy_owner(current_user: dict) -> bool:
    return (current_user.get("email") or "").strip().lower() in LEGACY_OWNER_ACCOUNTS


def _build_user_data_query(
    current_user: dict,
    include_empty_strings: bool = False,
) -> Dict[str, Any]:
    email = (current_user.get("email") or "").strip()
    email_norm = email.lower()
    clauses: List[Dict[str, Any]] = [
        {"user_email": email},
        {"user_email": {"$regex": f"^{re.escape(email_norm)}$", "$options": "i"}},
    ]
    if _is_legacy_owner(current_user):
        clauses.append({"user_email": {"$exists": False}})
        clauses.append({"user_email": None})
        if include_empty_strings:
            clauses.append({"user_email": ""})
    return {"$or": clauses}


def _check_doc_ownership(doc: dict, current_user: dict, action: str = "modify") -> None:
    doc_email = (doc.get("user_email") or "").strip().lower()
    current_email = (current_user.get("email") or "").strip().lower()
    if doc_email:
        if doc_email != current_email:
            raise HTTPException(status_code=403, detail=f"Not authorized to {action} this item")
    elif not _is_legacy_owner(current_user):
        raise HTTPException(status_code=403, detail=f"Not authorized to {action} this item")


# ---------- Expense Routes ----------
@api_router.post("/expenses", response_model=Expense)
async def create_expense(input: ExpenseCreate, current_user: dict = Depends(get_current_user)):
    expense_dict = input.model_dump()
    expense_obj = Expense(**expense_dict, user_email=current_user["email"])

    # store timestamp as datetime (UTC)
    doc = expense_obj.model_dump()
    if isinstance(doc.get("timestamp"), str):
        doc["timestamp"] = datetime.fromisoformat(doc["timestamp"])
    await db.expenses.insert_one(doc)
    return expense_obj

@api_router.get("/expenses", response_model=List[Expense])
async def get_expenses(
    filter: Optional[str] = None,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    month: Optional[str] = None,
    current_user: dict = Depends(get_current_user)
):
    query: Dict[str, Any] = _build_user_data_query(current_user)
    # 1. Custom Date range filter (highest priority)
    if from_date and to_date:
        query["date"] = {"$gte": from_date, "$lte": to_date}

    # 2. Specific Month filter (YYYY-MM)
    elif month:
        query["date"] = {"$gte": f"{month}-01", "$lte": f"{month}-31"}

    # 3. Quick filter
    elif filter and filter != "all":
        now = datetime.now(IST)
        if filter == "day":
            today_str = now.strftime("%Y-%m-%d")
            query["date"] = {"$gte": today_str, "$lte": today_str}
        elif filter == "week":
            start_date = now - timedelta(days=now.weekday())
            start_str = start_date.strftime("%Y-%m-%d")
            query["date"] = {"$gte": start_str}
        elif filter == "month":
            start_date = now.replace(day=1)
            start_str = start_date.strftime("%Y-%m-%d")
            query["date"] = {"$gte": start_str}
        elif filter == "last_month":
            first_this_month = now.replace(day=1)
            last_month_end = first_this_month - timedelta(days=1)
            last_month_start = last_month_end.replace(day=1)
            query["date"] = {
                "$gte": last_month_start.strftime("%Y-%m-%d"),
                "$lte": last_month_end.strftime("%Y-%m-%d")
            }

    docs = await db.expenses.find(query, {"_id": 0}).to_list(length=10000)

    for d in docs:
        if isinstance(d.get("timestamp"), str):
            d["timestamp"] = datetime.fromisoformat(d["timestamp"])

    docs.sort(key=lambda x: (x.get("date", ""), str(x.get("timestamp", ""))), reverse=True)
    return docs

@api_router.get("/monthly-summary", response_model=List[MonthlyBreakdownItem])
async def get_monthly_summary(current_user: dict = Depends(get_current_user)):
    query = _build_user_data_query(current_user)
    docs = await db.expenses.find(query, {"_id": 0}).to_list(length=10000)
    monthly_map: Dict[str, Dict[str, Any]] = {}

    for d in docs:
        date_str = d.get("date", "")
        if len(date_str) >= 7:
            ym = date_str[:7]  # "YYYY-MM"
            amt = float(d.get("amount", 0))
            cat = d.get("category", "Other")
            if ym not in monthly_map:
                monthly_map[ym] = {"total": 0.0, "count": 0, "categories": {}}
            monthly_map[ym]["total"] += amt
            monthly_map[ym]["count"] += 1
            monthly_map[ym]["categories"][cat] = monthly_map[ym]["categories"].get(cat, 0.0) + amt

    result = []
    for ym, data in sorted(monthly_map.items(), key=lambda x: x[0], reverse=True):
        cats = data["categories"]
        top_cat = max(cats.items(), key=lambda x: x[1])[0] if cats else "None"
        result.append(
            MonthlyBreakdownItem(
                month=ym,
                total=round(data["total"], 2),
                count=data["count"],
                top_category=top_cat,
                categories={k: round(v, 2) for k, v in cats.items()}
            )
        )
    return result

@api_router.patch("/expenses/{expense_id}", response_model=Expense)
async def update_expense(expense_id: str, input: ExpenseCreate, current_user: dict = Depends(get_current_user)):
    expense = await db.expenses.find_one({"id": expense_id})
    if not expense:
        raise HTTPException(status_code=404, detail="Expense not found")
    
    _check_doc_ownership(expense, current_user, "edit")

    expense_dict = input.model_dump()
    expense_dict["user_email"] = current_user["email"]
    
    result = await db.expenses.find_one_and_update(
        {"id": expense_id},
        {"$set": expense_dict},
        return_document=ReturnDocument.AFTER
    )

    if not result:
        raise HTTPException(status_code=404, detail="Expense not found")

    result.pop("_id", None)
    if isinstance(result.get("timestamp"), str):
        result["timestamp"] = datetime.fromisoformat(result["timestamp"])
    return result

@api_router.delete("/expenses/{expense_id}")
async def delete_expense(expense_id: str, current_user: dict = Depends(get_current_user)):
    expense = await db.expenses.find_one({"id": expense_id})
    if not expense:
        raise HTTPException(status_code=404, detail="Expense not found")
    
    _check_doc_ownership(expense, current_user, "delete")

    result = await db.expenses.delete_one({"id": expense_id})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Expense not found")
    return {"message": "Expense deleted successfully"}


# ---------- Debt Helpers & Routes ----------
async def find_debt_by_id_or_object_id(debt_id: str):
    debt = await db.debts.find_one({"id": debt_id})
    if debt:
        return debt
    debt = await db.debts.find_one({"_id": debt_id})
    if debt:
        return debt
    try:
        from bson import ObjectId
        if ObjectId.is_valid(debt_id):
            debt = await db.debts.find_one({"_id": ObjectId(debt_id)})
            if debt:
                return debt
    except Exception:
        pass
    return None

def check_debt_authorization(debt: dict, current_user: dict):
    _check_doc_ownership(debt, current_user, "edit")

@api_router.post("/debts", response_model=Debt)
async def create_debt(input: DebtCreate, current_user: dict = Depends(get_current_user)):
    debt_dict = input.model_dump()
    debt_obj = Debt(
        **debt_dict,
        original_amount=debt_dict.get("amount"),
        payments=[],
        user_email=current_user["email"]
    )
    doc = debt_obj.model_dump()
    if isinstance(doc.get("timestamp"), str):
        doc["timestamp"] = datetime.fromisoformat(doc["timestamp"])
    await db.debts.insert_one(doc)
    return debt_obj

@api_router.get("/debts", response_model=List[Debt])
async def get_debts(current_user: dict = Depends(get_current_user)):
    query = _build_user_data_query(current_user, include_empty_strings=True)
    docs = await db.debts.find(query).to_list(length=10000)
    for d in docs:
        # Guarantee stable 'id' exists in document and in MongoDB
        mongo_id = str(d.get("_id", ""))
        if not d.get("id"):
            d["id"] = mongo_id or str(uuid.uuid4())
            if "_id" in d:
                await db.debts.update_one({"_id": d["_id"]}, {"$set": {"id": d["id"]}})
        d.pop("_id", None)

        if isinstance(d.get("timestamp"), str):
            try:
                d["timestamp"] = datetime.fromisoformat(d["timestamp"])
            except Exception:
                d["timestamp"] = datetime.now(timezone.utc)
        elif not isinstance(d.get("timestamp"), datetime):
            d["timestamp"] = datetime.now(timezone.utc)

        if "payments" not in d or d["payments"] is None:
            d["payments"] = []
        else:
            for p in d["payments"]:
                if isinstance(p.get("timestamp"), str):
                    try:
                        p["timestamp"] = datetime.fromisoformat(p["timestamp"])
                    except Exception:
                        p["timestamp"] = datetime.now(timezone.utc)
                elif not isinstance(p.get("timestamp"), datetime):
                    p["timestamp"] = datetime.now(timezone.utc)

        if "original_amount" not in d or d["original_amount"] is None:
            total_paid = sum(float(p.get("amount", 0)) for p in d["payments"])
            d["original_amount"] = round(float(d.get("amount", 0)) + total_paid, 2)

    docs.sort(key=lambda x: x.get("date", ""), reverse=True)
    return docs

@api_router.patch("/debts/{debt_id}", response_model=Debt)
async def update_debt(debt_id: str, input: DebtUpdate, current_user: dict = Depends(get_current_user)):
    debt = await find_debt_by_id_or_object_id(debt_id)
    if not debt:
        raise HTTPException(status_code=404, detail="Debt not found")
    
    check_debt_authorization(debt, current_user)

    update_fields = {k: v for k, v in input.model_dump().items() if v is not None}
    if not update_fields:
        raise HTTPException(status_code=400, detail="No fields provided for update")

    # If debt was missing user_email, claim ownership for current user
    if not debt.get("user_email"):
        update_fields["user_email"] = current_user["email"]

    # If amount is updated and original_amount is not explicitly set, synchronize original_amount
    if "amount" in update_fields and "original_amount" not in update_fields:
        payments = debt.get("payments") or []
        if payments:
            update_fields["original_amount"] = round(float(update_fields["amount"]) + sum(float(p.get("amount", 0)) for p in payments), 2)
        else:
            update_fields["original_amount"] = float(update_fields["amount"])

    # Guarantee id is preserved
    if not debt.get("id"):
        update_fields["id"] = debt_id

    result = await db.debts.find_one_and_update(
        {"_id": debt["_id"]},
        {"$set": update_fields},
        return_document=ReturnDocument.AFTER
    )
    if not result:
        raise HTTPException(status_code=404, detail="Debt not found")
    result.pop("_id", None)
    if isinstance(result.get("timestamp"), str):
        try:
            result["timestamp"] = datetime.fromisoformat(result["timestamp"])
        except Exception:
            result["timestamp"] = datetime.now(timezone.utc)
    elif not isinstance(result.get("timestamp"), datetime):
        result["timestamp"] = datetime.now(timezone.utc)

    if "payments" not in result or result["payments"] is None:
        result["payments"] = []
    else:
        for p in result["payments"]:
            if isinstance(p.get("timestamp"), str):
                try:
                    p["timestamp"] = datetime.fromisoformat(p["timestamp"])
                except Exception:
                    p["timestamp"] = datetime.now(timezone.utc)
            elif not isinstance(p.get("timestamp"), datetime):
                p["timestamp"] = datetime.now(timezone.utc)

    if "original_amount" not in result or result["original_amount"] is None:
        total_paid = sum(float(p.get("amount", 0)) for p in result["payments"])
        result["original_amount"] = round(float(result.get("amount", 0)) + total_paid, 2)
    return result

@api_router.post("/debts/{debt_id}/payments", response_model=Debt)
async def add_debt_payment(
    debt_id: str,
    input: DebtPaymentCreate,
    current_user: dict = Depends(get_current_user)
):
    debt = await find_debt_by_id_or_object_id(debt_id)
    if not debt:
        raise HTTPException(status_code=404, detail="Debt not found")
    
    check_debt_authorization(debt, current_user)

    pay_amount = round(float(input.amount), 2)
    if pay_amount <= 0:
        raise HTTPException(status_code=400, detail="Payment amount must be greater than 0")

    existing_payments = debt.get("payments") or []
    original_amount = debt.get("original_amount")
    if original_amount is None:
        total_paid = sum(float(p.get("amount", 0)) for p in existing_payments)
        original_amount = round(float(debt.get("amount", 0)) + total_paid, 2)

    current_balance = float(debt.get("amount", 0))
    new_balance = round(max(0.0, current_balance - pay_amount), 2)
    new_status = "paid" if new_balance <= 0 else "pending"

    new_payment = DebtPayment(
        id=str(uuid.uuid4()),
        amount=pay_amount,
        date=input.date,
        notes=input.notes.strip() if input.notes else "",
        timestamp=datetime.now(timezone.utc)
    )
    payment_doc = new_payment.model_dump()
    if isinstance(payment_doc.get("timestamp"), str):
        payment_doc["timestamp"] = datetime.fromisoformat(payment_doc["timestamp"])

    set_fields = {
        "amount": new_balance,
        "status": new_status,
        "original_amount": original_amount,
    }
    if not debt.get("user_email"):
        set_fields["user_email"] = current_user["email"]
    if not debt.get("id"):
        set_fields["id"] = debt_id

    result = await db.debts.find_one_and_update(
        {"_id": debt["_id"]},
        {
            "$set": set_fields,
            "$push": {"payments": payment_doc}
        },
        return_document=ReturnDocument.AFTER
    )
    if not result:
        raise HTTPException(status_code=404, detail="Debt not found")
    result.pop("_id", None)
    if isinstance(result.get("timestamp"), str):
        try:
            result["timestamp"] = datetime.fromisoformat(result["timestamp"])
        except Exception:
            result["timestamp"] = datetime.now(timezone.utc)
    elif not isinstance(result.get("timestamp"), datetime):
        result["timestamp"] = datetime.now(timezone.utc)

    for p in result.get("payments", []):
        if isinstance(p.get("timestamp"), str):
            try:
                p["timestamp"] = datetime.fromisoformat(p["timestamp"])
            except Exception:
                p["timestamp"] = datetime.now(timezone.utc)
        elif not isinstance(p.get("timestamp"), datetime):
            p["timestamp"] = datetime.now(timezone.utc)
    return result

@api_router.delete("/debts/{debt_id}/payments/{payment_id}", response_model=Debt)
async def delete_debt_payment(
    debt_id: str,
    payment_id: str,
    current_user: dict = Depends(get_current_user)
):
    debt = await find_debt_by_id_or_object_id(debt_id)
    if not debt:
        raise HTTPException(status_code=404, detail="Debt not found")
    
    check_debt_authorization(debt, current_user)

    payments = debt.get("payments") or []
    target_payment = next((p for p in payments if p.get("id") == payment_id), None)
    if not target_payment:
        raise HTTPException(status_code=404, detail="Payment record not found")

    revert_amount = float(target_payment.get("amount", 0))
    current_balance = float(debt.get("amount", 0))
    new_balance = round(current_balance + revert_amount, 2)
    new_status = "paid" if new_balance <= 0 else "pending"

    result = await db.debts.find_one_and_update(
        {"_id": debt["_id"]},
        {
            "$set": {
                "amount": new_balance,
                "status": new_status,
            },
            "$pull": {"payments": {"id": payment_id}}
        },
        return_document=ReturnDocument.AFTER
    )
    if not result:
        raise HTTPException(status_code=404, detail="Debt not found")
    result.pop("_id", None)
    if isinstance(result.get("timestamp"), str):
        try:
            result["timestamp"] = datetime.fromisoformat(result["timestamp"])
        except Exception:
            result["timestamp"] = datetime.now(timezone.utc)
    elif not isinstance(result.get("timestamp"), datetime):
        result["timestamp"] = datetime.now(timezone.utc)

    for p in result.get("payments", []):
        if isinstance(p.get("timestamp"), str):
            try:
                p["timestamp"] = datetime.fromisoformat(p["timestamp"])
            except Exception:
                p["timestamp"] = datetime.now(timezone.utc)
        elif not isinstance(p.get("timestamp"), datetime):
            p["timestamp"] = datetime.now(timezone.utc)
    return result

@api_router.delete("/debts/{debt_id}")
async def delete_debt(debt_id: str, current_user: dict = Depends(get_current_user)):
    debt = await find_debt_by_id_or_object_id(debt_id)
    if not debt:
        raise HTTPException(status_code=404, detail="Debt not found")
    
    check_debt_authorization(debt, current_user)

    result = await db.debts.delete_one({"_id": debt["_id"]})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Debt not found")
    return {"message": "Debt deleted successfully"}


# ---------- Limit Routes ----------
@api_router.post("/limit", response_model=Limit)
async def create_or_update_limit(input: LimitCreate, current_user: dict = Depends(get_current_user)):
    limit_id = f"limit_{current_user['email']}"
    limit_obj = Limit(id=limit_id, **input.model_dump())
    doc = limit_obj.model_dump()
    await db.limits.update_one({"id": limit_id}, {"$set": doc}, upsert=True)
    return limit_obj

@api_router.get("/limit", response_model=Optional[Limit])
async def get_limit(current_user: dict = Depends(get_current_user)):
    limit_id = f"limit_{current_user['email']}"
    limit = await db.limits.find_one({"id": limit_id}, {"_id": 0})
    if not limit:
        legacy_limit = (
            await db.limits.find_one({"id": "limit_settings"}, {"_id": 0})
            if _is_legacy_owner(current_user)
            else None
        )
        if legacy_limit:
            return Limit(
                id=limit_id,
                weekly_limit=legacy_limit.get("weekly_limit", 0),
                monthly_limit=legacy_limit.get("monthly_limit", 0),
                reminder_enabled=legacy_limit.get("reminder_enabled", True),
                reminder_time=legacy_limit.get("reminder_time", "21:00"),
            )
        return Limit(id=limit_id, weekly_limit=0, monthly_limit=0, reminder_enabled=True, reminder_time="21:00")
    return limit


# ---------- Summary Route ----------
@api_router.get("/summary", response_model=Summary)
async def get_summary(current_user: dict = Depends(get_current_user)):
    now = datetime.now(IST)

    today_date = now.strftime("%Y-%m-%d")
    week_start = now - timedelta(days=now.weekday())
    week_start_date = week_start.strftime("%Y-%m-%d")
    month_start = now.replace(day=1)
    month_start_date = month_start.strftime("%Y-%m-%d")

    expense_query = _build_user_data_query(current_user)
    all_expenses = await db.expenses.find(expense_query, {"_id": 0}).to_list(length=10000)

    total_today = sum(e["amount"] for e in all_expenses if e.get("date") == today_date)
    total_week = sum(e["amount"] for e in all_expenses if e.get("date", "") >= week_start_date)
    total_month = sum(e["amount"] for e in all_expenses if e.get("date", "") >= month_start_date)

    limit_id = f"limit_{current_user['email']}"
    limit = await db.limits.find_one({"id": limit_id}, {"_id": 0})
    if not limit and _is_legacy_owner(current_user):
        limit = await db.limits.find_one({"id": "limit_settings"}, {"_id": 0})

    if not limit:
        weekly_limit = 0
        monthly_limit = 0
    else:
        weekly_limit = limit.get("weekly_limit", 0)
        monthly_limit = limit.get("monthly_limit", 0)

    remaining_week = weekly_limit - total_week
    remaining_month = monthly_limit - total_month

    weekly_warning = "none"
    if weekly_limit > 0:
        weekly_percent = (total_week / weekly_limit) * 100
        if weekly_percent >= 100:
            weekly_warning = "red"
        elif weekly_percent >= 80:
            weekly_warning = "yellow"

    monthly_warning = "none"
    if monthly_limit > 0:
        monthly_percent = (total_month / monthly_limit) * 100
        if monthly_percent >= 100:
            monthly_warning = "red"
        elif monthly_percent >= 80:
            monthly_warning = "yellow"

    debt_query = _build_user_data_query(current_user, include_empty_strings=True)
    all_debts = await db.debts.find(debt_query, {"_id": 0}).to_list(length=10000)
    money_gave = sum(d["amount"] for d in all_debts if d.get("debt_type") == "gave" and d.get("status") == "pending")
    money_owe = sum(d["amount"] for d in all_debts if d.get("debt_type") == "owe" and d.get("status") == "pending")

    return Summary(
        total_today=round(total_today, 2),
        total_week=round(total_week, 2),
        total_month=round(total_month, 2),
        weekly_limit=round(weekly_limit, 2),
        monthly_limit=round(monthly_limit, 2),
        remaining_week=round(remaining_week, 2),
        remaining_month=round(remaining_month, 2),
        money_gave=round(money_gave, 2),
        money_owe=round(money_owe, 2),
        weekly_warning=weekly_warning,
        monthly_warning=monthly_warning,
    )


# ---------- Bank / UPI SMS Auto-Parser & Webhook Routes ----------
def make_user_sms_key(email: str) -> str:
    return hashlib.sha256(f"{email.lower().strip()}_mb_sms_webhook_v1".encode()).hexdigest()[:16]


def parse_indian_bank_sms(raw_text: str) -> Optional[Dict[str, Any]]:
    if not raw_text or not raw_text.strip():
        return None
    text = raw_text.strip()
    lower = text.lower()

    # Ignore OTP-only messages unless debit is explicitly mentioned
    if ("otp" in lower or "one time password" in lower or "verification code" in lower) and not any(
        w in lower for w in ["debited", "spent", "paid", "deducted", "sent"]
    ):
        return None

    # Check if debit/spend keywords exist
    debit_keywords = [
        "debited",
        "spent",
        "paid",
        "sent",
        "withdrawn",
        "purchase",
        "deducted",
        "txn of",
        "trf to",
        "transferred",
        "dr.",
        "dr ",
        "upi",
    ]
    is_credit_only = any(w in lower for w in ["credited", "received", "refund"]) and not any(
        w in lower for w in ["debited", "spent", "paid", "sent", "dr"]
    )
    if is_credit_only:
        return None

    if not any(k in lower for k in debit_keywords):
        return None

    # Extract amount: Rs. 450.00, INR 1,250.50, ₹85, debited by 210.00
    amount_patterns = [
        r"(?:rs\.?|inr|₹|amt)\s*[:\-]?\s*([0-9,]+(?:\.[0-9]{1,2})?)",
        r"debited\s+(?:by|with|for)?\s*(?:rs\.?|inr|₹)?\s*([0-9,]+(?:\.[0-9]{1,2})?)",
        r"spent\s+(?:rs\.?|inr|₹)?\s*([0-9,]+(?:\.[0-9]{1,2})?)",
        r"paid\s+(?:rs\.?|inr|₹)?\s*([0-9,]+(?:\.[0-9]{1,2})?)",
    ]
    amount = None
    for pat in amount_patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            try:
                val = float(m.group(1).replace(",", ""))
                if val > 0:
                    amount = round(val, 2)
                    break
            except ValueError:
                pass

    if not amount:
        return None

    # Extract merchant / payee
    payee = None
    payee_patterns = [
        r"(?:to\s+vpa|to|at|towards|trf\s+to|paid\s+to|sent\s+to)\s+([A-Za-z0-9_.\-@ &]{2,35}?)(?:\s+on\b|\s+ref\b|\s+upi\b|\s+via\b|\s+avl\b|\s+bal\b|\.|\,|$)",
        r"upi[\/\-][0-9]+[\/\-]([A-Za-z0-9_.\- ]{2,30}?)(?:[\/\-]|\.|\s|$)",
        r"info\s*:\s*([A-Za-z0-9_.\-\/ ]{3,35}?)(?:\.|\,|$)",
    ]
    for pat in payee_patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            candidate = m.group(1).strip(" .,-:/")
            if candidate and not candidate.lower().startswith(("a/c", "ac ", "account", "xx", "card")):
                if "@" in candidate:
                    candidate = candidate.split("@")[0]
                candidate = re.sub(r"\s+", " ", candidate).strip()
                if len(candidate) >= 2:
                    payee = candidate.title()
                    break

    if not payee:
        payee = "Bank / UPI Debit"

    # Auto-detect category
    combined = f"{payee} {text}".lower()
    category = "Other"
    category_Keywords = {
        "Food": ["swiggy", "zomato", "food", "restaurant", "cafe", "coffee", "tea", "bakery", "hotel", "domino", "kfc", "mcdonald", "blinkit", "zepto", "bigbasket", "eatsure", "tiffin", "mess", "canteen", "milk"],
        "Travel": ["rapido", "uber", "ola", "irctc", "redbus", "bus", "metro", "bmtc", "petrol", "fuel", "hpcl", "bpcl", "iocl", "shell", "fastag", "toll", "auto", "cab", "train", "flight"],
        "Shopping": ["amazon", "flipkart", "myntra", "ajio", "meesho", "dmart", "reliance", "zudio", "decathlon", "mall", "store", "mart", "supermarket", "grocer"],
        "Bills": ["jio", "airtel", "vi ", "vodafone", "bsnl", "bescom", "electricity", "water", "gas", "broadband", "wifi", "recharge", "billdesk", "act fibernet", "tataplay", "bill"],
        "Entertainment": ["netflix", "spotify", "hotstar", "prime", "bookmyshow", "pvr", "inox", "youtube", "movie", "game"],
        "Healthcare": ["apollo", "medplus", "pharmacy", "hospital", "clinic", "doctor", "1mg", "pharmeasy", "medical", "health", "lab", "medicine"],
        "Education": ["udemy", "coursera", "college", "school", "fees", "book", "course", "tuition", "exam"],
    }
    for cat, words in category_Keywords.items():
        if any(w in combined for w in words):
            category = cat
            break

    today_ist = datetime.now(IST).strftime("%Y-%m-%d")
    return {
        "id": str(uuid.uuid4()),
        "title": payee,
        "amount": amount,
        "category": category,
        "date": today_ist,
        "raw_text": text[:500],
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


@api_router.get("/sms-webhook-info")
async def get_sms_webhook_info(current_user: dict = Depends(get_current_user)):
    key = make_user_sms_key(current_user["email"])
    await db.users.update_one(
        {"email": current_user["email"]},
        {"$set": {"sms_webhook_key": key}},
    )
    return {
        "webhook_key": key,
        "user_email": current_user["email"],
    }


@api_router.api_route("/sms-webhook/{webhook_key}", methods=["GET", "POST"])
async def receive_sms_webhook(
    webhook_key: str,
    request: Request,
    text: Optional[str] = Query(None),
    sender: Optional[str] = Query(None),
):
    # Find user by webhook_key or verify against default users
    user = await db.users.find_one({"sms_webhook_key": webhook_key})
    user_email = user["email"] if user else None

    if not user_email:
        all_users = await db.users.find({}, {"email": 1}).to_list(length=100)
        for u in all_users:
            if u.get("email") and make_user_sms_key(u["email"]) == webhook_key:
                user_email = u["email"]
                await db.users.update_one({"email": user_email}, {"$set": {"sms_webhook_key": webhook_key}})
                break

    if not user_email:
        raise HTTPException(status_code=404, detail="Invalid SMS webhook key")

    sms_text = text or ""
    if not sms_text and request.method == "POST":
        try:
            body = await request.json()
            sms_text = body.get("text") or body.get("message") or body.get("sms") or body.get("body") or ""
        except Exception:
            try:
                raw_bytes = await request.body()
                sms_text = raw_bytes.decode("utf-8", errors="ignore")
            except Exception:
                sms_text = ""

    parsed = parse_indian_bank_sms(sms_text)
    if not parsed:
        return {"status": "ignored", "reason": "Not a recognized debit SMS or no amount found"}

    parsed["user_email"] = user_email
    parsed["sender"] = sender or "Bank SMS"
    await db.pending_sms.insert_one(dict(parsed))
    return {"status": "queued", "item": parsed}


@api_router.get("/pending-sms")
async def get_pending_sms(current_user: dict = Depends(get_current_user)):
    user_q = _build_user_data_query(current_user)
    query = {
        "$and": [
            {"status": "pending"},
            user_q,
        ]
    }
    items = await db.pending_sms.find(query, {"_id": 0}).sort("created_at", -1).to_list(length=100)
    return items


@api_router.delete("/pending-sms/{sms_id}")
async def delete_pending_sms(sms_id: str, current_user: dict = Depends(get_current_user)):
    item = await db.pending_sms.find_one({"id": sms_id})
    if item:
        _check_doc_ownership(item, current_user, "delete")
    await db.pending_sms.delete_one({"id": sms_id})
    return {"message": "Pending SMS removed"}


# ---------- My Savings (Secret Code Protected Vault) ----------
def _verify_user_savings_code(user_doc: dict, secret_code: str):
    code_hash = user_doc.get("savings_code_hash")
    if not code_hash:
        raise HTTPException(
            status_code=400,
            detail="Secret savings code has not been set up yet",
        )
    if not secret_code or not verify_password(secret_code.strip(), code_hash):
        raise HTTPException(status_code=403, detail="Incorrect secret code")


async def _compute_user_savings_summary(user_email: str) -> Dict[str, Any]:
    email_norm = (user_email or "").strip().lower()
    query = {
        "$or": [
            {"user_email": {"$regex": f"^{re.escape(email_norm)}$", "$options": "i"}},
            {"user_email": user_email},
        ]
    }
    docs = await db.savings_transactions.find(query, {"_id": 0}).to_list(length=10000)
    goal_docs = await db.savings_goals.find(query, {"_id": 0}).to_list(length=500)

    goal_map = {g["id"]: g for g in goal_docs if g.get("id")}
    goal_totals: Dict[str, float] = {gid: 0.0 for gid in goal_map}

    def _sort_key_asc(d: dict):
        ts = d.get("timestamp")
        if isinstance(ts, datetime):
            ts_iso = ts.isoformat()
        elif isinstance(ts, str):
            ts_iso = ts
        else:
            ts_iso = ""
        return (d.get("date", ""), ts_iso)

    docs.sort(key=_sort_key_asc)

    running_balance = 0.0
    cash_balance = 0.0
    online_balance = 0.0
    total_added = 0.0
    total_deducted = 0.0

    for d in docs:
        amt = round(float(d.get("amount", 0)), 2)
        gid = d.get("goal_id") or None
        tx_mode = (d.get("mode") or "online").strip().lower()
        if tx_mode not in ("cash", "online"):
            tx_mode = "online"
        d["mode"] = tx_mode

        if d.get("tx_type") == "deduct":
            running_balance = round(running_balance - amt, 2)
            total_deducted = round(total_deducted + amt, 2)
            if tx_mode == "cash":
                cash_balance = round(cash_balance - amt, 2)
            else:
                online_balance = round(online_balance - amt, 2)
            if gid and gid in goal_totals:
                goal_totals[gid] = round(goal_totals[gid] - amt, 2)
        else:
            running_balance = round(running_balance + amt, 2)
            total_added = round(total_added + amt, 2)
            if tx_mode == "cash":
                cash_balance = round(cash_balance + amt, 2)
            else:
                online_balance = round(online_balance + amt, 2)
            if gid and gid in goal_totals:
                goal_totals[gid] = round(goal_totals[gid] + amt, 2)
        d["balance_after"] = running_balance
        d["goal_id"] = gid
        d["goal_name"] = goal_map[gid]["name"] if gid and gid in goal_map else None

        ts = d.get("timestamp")
        if isinstance(ts, str):
            try:
                d["timestamp"] = datetime.fromisoformat(ts)
            except Exception:
                d["timestamp"] = datetime.now(timezone.utc)
        elif not isinstance(ts, datetime):
            d["timestamp"] = datetime.now(timezone.utc)

    enriched_goals = []
    for g in goal_docs:
        gid = g["id"]
        saved_amt = round(max(0.0, goal_totals.get(gid, 0.0)), 2)
        target_amt = round(float(g.get("target_amount", 0) or 0), 2)
        pct = round(min(100.0, (saved_amt / target_amt) * 100), 1) if target_amt > 0 else 0.0
        enriched_goals.append({
            "id": gid,
            "name": g.get("name", "Savings Goal"),
            "target_amount": target_amt,
            "saved_amount": saved_amt,
            "progress_pct": pct,
            "emoji": g.get("emoji", "🎯"),
            "notes": g.get("notes", ""),
        })

    docs_desc = sorted(docs, key=_sort_key_asc, reverse=True)
    total_sum = round(cash_balance + online_balance, 2)
    return {
        "balance": total_sum,
        "cash_balance": round(cash_balance, 2),
        "online_balance": round(online_balance, 2),
        "total_added": round(total_added, 2),
        "total_deducted": round(total_deducted, 2),
        "transactions": docs_desc,
        "goals": enriched_goals,
    }


@api_router.get("/savings/status")
async def get_savings_status(current_user: dict = Depends(get_current_user)):
    return {
        "has_secret_code": bool(current_user.get("savings_code_hash")),
    }


@api_router.post("/savings/setup-code")
async def setup_savings_code(
    input: SavingsCodeSetup,
    current_user: dict = Depends(get_current_user),
):
    new_code = (input.secret_code or "").strip()
    if len(new_code) < 4:
        raise HTTPException(
            status_code=400,
            detail="Secret code must be at least 4 characters long",
        )

    existing_hash = current_user.get("savings_code_hash")
    if existing_hash:
        verified = False
        if input.current_secret_code and verify_password(input.current_secret_code.strip(), existing_hash):
            verified = True
        elif input.account_password and verify_password(input.account_password, current_user.get("password", "")):
            verified = True

        if not verified:
            raise HTTPException(
                status_code=403,
                detail="Provide your current secret code or account login password to update it",
            )

    new_hash = get_password_hash(new_code)
    await db.users.update_one(
        {"email": current_user["email"]},
        {"$set": {"savings_code_hash": new_hash}},
    )
    return {"message": "Secret savings code saved successfully", "has_secret_code": True}


@api_router.post("/savings/unlock")
async def unlock_savings(
    input: SavingsCodeVerify,
    current_user: dict = Depends(get_current_user),
):
    _verify_user_savings_code(current_user, input.secret_code)
    return await _compute_user_savings_summary(current_user["email"])


@api_router.post("/savings/transactions")
async def create_savings_transaction(
    input: SavingsTransactionCreate,
    current_user: dict = Depends(get_current_user),
):
    _verify_user_savings_code(current_user, input.secret_code)

    tx_type = (input.tx_type or "").strip().lower()
    if tx_type not in ("add", "deduct"):
        raise HTTPException(status_code=400, detail="tx_type must be 'add' or 'deduct'")

    tx_mode = (input.mode or "online").strip().lower()
    if tx_mode not in ("cash", "online"):
        raise HTTPException(status_code=400, detail="mode must be 'cash' or 'online'")

    amount = round(float(input.amount), 2)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be greater than 0")

    date_str = (input.date or "").strip()
    if not date_str:
        date_str = datetime.now(IST).strftime("%Y-%m-%d")

    summary = await _compute_user_savings_summary(current_user["email"])
    if tx_type == "deduct":
        if amount > summary["balance"]:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot deduct ₹{amount:.2f}: current total savings is ₹{summary['balance']:.2f}",
            )
        bucket_bal = summary["cash_balance"] if tx_mode == "cash" else summary["online_balance"]
        if amount > bucket_bal:
            label = "Cash" if tx_mode == "cash" else "Online"
            raise HTTPException(
                status_code=400,
                detail=f"Cannot deduct ₹{amount:.2f} from {label}: available {label} balance is ₹{bucket_bal:.2f}",
            )

    new_balance = round(
        summary["balance"] + amount if tx_type == "add" else summary["balance"] - amount,
        2,
    )

    tx_obj = SavingsTransaction(
        tx_type=tx_type,
        mode=tx_mode,
        amount=amount,
        date=date_str,
        notes=(input.notes or "").strip(),
        goal_id=input.goal_id or None,
        balance_after=new_balance,
        user_email=current_user["email"],
    )
    doc = tx_obj.model_dump()
    if isinstance(doc.get("timestamp"), str):
        doc["timestamp"] = datetime.fromisoformat(doc["timestamp"])
    await db.savings_transactions.insert_one(doc)

    return await _compute_user_savings_summary(current_user["email"])


@api_router.patch("/savings/transactions/{tx_id}")
async def update_savings_transaction(
    tx_id: str,
    input: SavingsTransactionUpdate,
    current_user: dict = Depends(get_current_user),
):
    _verify_user_savings_code(current_user, input.secret_code)

    email_norm = (current_user.get("email") or "").strip().lower()
    tx = await db.savings_transactions.find_one({"id": tx_id})
    if not tx:
        raise HTTPException(status_code=404, detail="Savings entry not found")

    tx_email = (tx.get("user_email") or "").strip().lower()
    if tx_email and email_norm and tx_email != email_norm:
        raise HTTPException(status_code=403, detail="Not authorized to edit this entry")

    update_fields: Dict[str, Any] = {}
    new_tx_type = (input.tx_type or tx.get("tx_type", "add")).strip().lower()
    if new_tx_type not in ("add", "deduct"):
        raise HTTPException(status_code=400, detail="tx_type must be 'add' or 'deduct'")
    update_fields["tx_type"] = new_tx_type

    old_mode = (tx.get("mode") or "online").strip().lower()
    if old_mode not in ("cash", "online"):
        old_mode = "online"
    new_mode = (input.mode or old_mode).strip().lower()
    if new_mode not in ("cash", "online"):
        raise HTTPException(status_code=400, detail="mode must be 'cash' or 'online'")
    update_fields["mode"] = new_mode

    new_amount = round(float(input.amount if input.amount is not None else tx.get("amount", 0)), 2)
    if new_amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be greater than 0")
    update_fields["amount"] = new_amount

    if input.date is not None:
        clean_date = input.date.strip()
        if clean_date:
            update_fields["date"] = clean_date

    if input.notes is not None:
        update_fields["notes"] = input.notes.strip()

    if input.goal_id != "":
        update_fields["goal_id"] = input.goal_id or None

    # Validate overall and per-mode balances remain non-negative after edit
    summary = await _compute_user_savings_summary(current_user["email"])
    old_amt = float(tx.get("amount", 0))
    old_effect = -old_amt if tx.get("tx_type") == "deduct" else old_amt
    new_effect = -new_amount if new_tx_type == "deduct" else new_amount
    projected_balance = round(summary["balance"] - old_effect + new_effect, 2)
    if projected_balance < 0:
        raise HTTPException(
            status_code=400,
            detail="Edit would make total savings balance negative",
        )

    proj_cash = summary["cash_balance"] - (old_effect if old_mode == "cash" else 0.0) + (new_effect if new_mode == "cash" else 0.0)
    proj_online = summary["online_balance"] - (old_effect if old_mode == "online" else 0.0) + (new_effect if new_mode == "online" else 0.0)
    if round(proj_cash, 2) < 0:
        raise HTTPException(status_code=400, detail="Edit would make Cash savings balance negative")
    if round(proj_online, 2) < 0:
        raise HTTPException(status_code=400, detail="Edit would make Online savings balance negative")

    await db.savings_transactions.update_one({"id": tx_id}, {"$set": update_fields})
    return await _compute_user_savings_summary(current_user["email"])


@api_router.delete("/savings/transactions/{tx_id}")
async def delete_savings_transaction(
    tx_id: str,
    request: Request,
    secret_code: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    code = secret_code or request.headers.get("X-Savings-Code") or ""
    _verify_user_savings_code(current_user, code)

    email_norm = (current_user.get("email") or "").strip().lower()
    tx = await db.savings_transactions.find_one({"id": tx_id})
    if not tx:
        raise HTTPException(status_code=404, detail="Savings entry not found")

    tx_email = (tx.get("user_email") or "").strip().lower()
    if tx_email and email_norm and tx_email != email_norm:
        raise HTTPException(status_code=403, detail="Not authorized to delete this entry")

    await db.savings_transactions.delete_one({"id": tx_id})
    return await _compute_user_savings_summary(current_user["email"])


@api_router.post("/savings/goals")
async def create_savings_goal(
    input: SavingsGoalCreate,
    current_user: dict = Depends(get_current_user),
):
    _verify_user_savings_code(current_user, input.secret_code)

    name = (input.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Goal name is required")
    target = round(float(input.target_amount), 2)
    if target <= 0:
        raise HTTPException(status_code=400, detail="Target amount must be greater than 0")

    goal_obj = SavingsGoal(
        name=name,
        target_amount=target,
        emoji=(input.emoji or "🎯").strip() or "🎯",
        notes=(input.notes or "").strip(),
        user_email=current_user["email"],
    )
    doc = goal_obj.model_dump()
    if isinstance(doc.get("created_at"), str):
        doc["created_at"] = datetime.fromisoformat(doc["created_at"])
    await db.savings_goals.insert_one(doc)
    return await _compute_user_savings_summary(current_user["email"])


@api_router.patch("/savings/goals/{goal_id}")
async def update_savings_goal(
    goal_id: str,
    input: SavingsGoalUpdate,
    current_user: dict = Depends(get_current_user),
):
    _verify_user_savings_code(current_user, input.secret_code)

    email_norm = (current_user.get("email") or "").strip().lower()
    goal = await db.savings_goals.find_one({"id": goal_id})
    if not goal:
        raise HTTPException(status_code=404, detail="Savings goal not found")
    if goal.get("user_email") and goal["user_email"].strip().lower() != email_norm:
        raise HTTPException(status_code=403, detail="Not authorized to edit this goal")

    updates: Dict[str, Any] = {}
    if input.name is not None and input.name.strip():
        updates["name"] = input.name.strip()
    if input.target_amount is not None:
        t = round(float(input.target_amount), 2)
        if t <= 0:
            raise HTTPException(status_code=400, detail="Target amount must be greater than 0")
        updates["target_amount"] = t
    if input.emoji is not None:
        updates["emoji"] = input.emoji.strip() or "🎯"
    if input.notes is not None:
        updates["notes"] = input.notes.strip()

    if updates:
        await db.savings_goals.update_one({"id": goal_id}, {"$set": updates})
    return await _compute_user_savings_summary(current_user["email"])


@api_router.delete("/savings/goals/{goal_id}")
async def delete_savings_goal(
    goal_id: str,
    request: Request,
    secret_code: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    code = secret_code or request.headers.get("X-Savings-Code") or ""
    _verify_user_savings_code(current_user, code)

    email_norm = (current_user.get("email") or "").strip().lower()
    goal = await db.savings_goals.find_one({"id": goal_id})
    if not goal:
        raise HTTPException(status_code=404, detail="Savings goal not found")
    if goal.get("user_email") and goal["user_email"].strip().lower() != email_norm:
        raise HTTPException(status_code=403, detail="Not authorized to delete this goal")

    await db.savings_goals.delete_one({"id": goal_id})
    await db.savings_transactions.update_many(
        {"goal_id": goal_id},
        {"$set": {"goal_id": None}},
    )
    return await _compute_user_savings_summary(current_user["email"])


# ---------- Cross-Device Sync: No-Spend Days ----------
@api_router.get("/no-spend-days")
async def get_no_spend_days_api(current_user: dict = Depends(get_current_user)):
    email_norm = (current_user.get("email") or "").strip().lower()
    docs = await db.no_spend_days.find(
        {"$or": [{"user_email": {"$regex": f"^{re.escape(email_norm)}$", "$options": "i"}}, {"user_email": current_user["email"]}]},
        {"_id": 0, "date": 1},
    ).to_list(length=1000)
    dates = sorted({d["date"] for d in docs if d.get("date")})
    return dates[-60:]


@api_router.post("/no-spend-days")
async def add_no_spend_day_api(
    input: NoSpendDayCreate,
    current_user: dict = Depends(get_current_user),
):
    date_str = (input.date or "").strip()
    if not date_str:
        raise HTTPException(status_code=400, detail="Date is required")
    await db.no_spend_days.update_one(
        {"user_email": current_user["email"], "date": date_str},
        {"$set": {"user_email": current_user["email"], "date": date_str, "updated_at": datetime.now(timezone.utc)}},
        upsert=True,
    )
    return await get_no_spend_days_api(current_user)


@api_router.delete("/no-spend-days/{date_str}")
async def remove_no_spend_day_api(
    date_str: str,
    current_user: dict = Depends(get_current_user),
):
    email_norm = (current_user.get("email") or "").strip().lower()
    await db.no_spend_days.delete_many({
        "date": date_str,
        "$or": [{"user_email": {"$regex": f"^{re.escape(email_norm)}$", "$options": "i"}}, {"user_email": current_user["email"]}],
    })
    return await get_no_spend_days_api(current_user)


# ---------- Custom Expense Categories ----------
DEFAULT_CATEGORY_NAMES = {
    "food", "travel", "shopping", "bills", "entertainment", "healthcare", "education", "other"
}


def _infer_custom_category_style(name: str):
    low = name.lower()
    if any(w in low for w in ["donat", "charity", "gift"]):
        return ("🎁", "#ec4899")
    if any(w in low for w in ["gadget", "electronic", "tech", "laptop", "phone"]):
        return ("💻", "#06b6d4")
    if any(w in low for w in ["rent", "home", "house", "pg"]):
        return ("🏠", "#8b5cf6")
    if any(w in low for w in ["gym", "fit", "sport"]):
        return ("🏋️", "#10b981")
    return ("🏷️", "#667eea")


@api_router.get("/categories", response_model=List[CustomCategory])
async def get_custom_categories(current_user: dict = Depends(get_current_user)):
    email_norm = (current_user.get("email") or "").strip().lower()
    user_filter = {
        "$or": [
            {"user_email": {"$regex": f"^{re.escape(email_norm)}$", "$options": "i"}},
            {"user_email": current_user["email"]},
        ]
    }
    docs = await db.categories.find(user_filter, {"_id": 0}).to_list(length=200)
    known_lower = {
        str(d.get("name", "")).strip().lower()
        for d in docs
        if d.get("name")
    }

    # Recover any custom category names already saved on the user's expenses across devices
    expense_cats = await db.expenses.distinct("category", _build_user_data_query(current_user))
    for raw_cat in expense_cats:
        clean_cat = str(raw_cat or "").strip()
        if not clean_cat:
            continue
        low = clean_cat.lower()
        if low in DEFAULT_CATEGORY_NAMES or low in known_lower:
            continue
        emoji, color = _infer_custom_category_style(clean_cat)
        recovered = CustomCategory(
            name=clean_cat,
            emoji=emoji,
            color=color,
            user_email=current_user["email"],
        )
        rec_doc = recovered.model_dump()
        if isinstance(rec_doc.get("created_at"), str):
            rec_doc["created_at"] = datetime.fromisoformat(rec_doc["created_at"])
        try:
            await db.categories.insert_one(dict(rec_doc))
            docs.append(rec_doc)
            known_lower.add(low)
        except Exception:
            pass

    active_docs = [d for d in docs if not d.get("deleted")]
    for d in active_docs:
        if isinstance(d.get("created_at"), str):
            try:
                d["created_at"] = datetime.fromisoformat(d["created_at"])
            except Exception:
                d["created_at"] = datetime.now(timezone.utc)
    return active_docs


@api_router.post("/categories", response_model=CustomCategory)
async def create_custom_category(
    input: CustomCategoryCreate,
    current_user: dict = Depends(get_current_user),
):
    name = (input.name or "").strip()
    if not name or len(name) > 30:
        raise HTTPException(status_code=400, detail="Category name must be 1 to 30 characters")

    if name.lower() in DEFAULT_CATEGORY_NAMES:
        raise HTTPException(status_code=400, detail="This is already a built-in category")

    email_norm = (current_user.get("email") or "").strip().lower()
    all_user_docs = await db.categories.find(
        {"$or": [{"user_email": {"$regex": f"^{re.escape(email_norm)}$", "$options": "i"}}, {"user_email": current_user["email"]}]},
    ).to_list(length=200)

    matched = next(
        (d for d in all_user_docs if str(d.get("name", "")).strip().lower() == name.lower()),
        None,
    )
    if matched:
        if not matched.get("deleted"):
            raise HTTPException(status_code=400, detail="Category already exists")
        # Restore soft-deleted category
        emoji = (input.emoji or "🏷️").strip() or "🏷️"
        color = (input.color or "#667eea").strip() or "#667eea"
        await db.categories.update_one(
            {"id": matched["id"]},
            {"$set": {"name": name, "emoji": emoji, "color": color, "deleted": False}},
        )
        matched["name"] = name
        matched["emoji"] = emoji
        matched["color"] = color
        matched.pop("_id", None)
        return CustomCategory(**matched)

    cat_obj = CustomCategory(
        name=name,
        emoji=(input.emoji or "🏷️").strip() or "🏷️",
        color=(input.color or "#667eea").strip() or "#667eea",
        user_email=current_user["email"],
    )
    doc = cat_obj.model_dump()
    if isinstance(doc.get("created_at"), str):
        doc["created_at"] = datetime.fromisoformat(doc["created_at"])
    await db.categories.insert_one(doc)
    return cat_obj


@api_router.delete("/categories/{category_id}")
async def delete_custom_category(
    category_id: str,
    current_user: dict = Depends(get_current_user),
):
    email_norm = (current_user.get("email") or "").strip().lower()
    cat = await db.categories.find_one({"id": category_id})
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found")
    if cat.get("user_email") and cat["user_email"].strip().lower() != email_norm:
        raise HTTPException(status_code=403, detail="Not authorized to delete this category")
    await db.categories.update_one({"id": category_id}, {"$set": {"deleted": True}})
    return {"message": "Category deleted successfully"}


# ---------- Financial Notes & Lists ----------
@api_router.get("/notes", response_model=List[FinanceNote])
async def get_notes(current_user: dict = Depends(get_current_user)):
    email_norm = (current_user.get("email") or "").strip().lower()
    query = {
        "$or": [
            {"user_email": {"$regex": f"^{re.escape(email_norm)}$", "$options": "i"}},
            {"user_email": current_user["email"]},
        ]
    }
    docs = await db.notes.find(query, {"_id": 0}).to_list(length=1000)
    for d in docs:
        ts = d.get("timestamp")
        if isinstance(ts, str):
            try:
                d["timestamp"] = datetime.fromisoformat(ts)
            except Exception:
                d["timestamp"] = datetime.now(timezone.utc)
        elif not isinstance(ts, datetime):
            d["timestamp"] = datetime.now(timezone.utc)

    docs.sort(
        key=lambda x: (
            1 if x.get("pinned") else 0,
            x.get("date", "") or "",
            str(x.get("timestamp", "")),
        ),
        reverse=True,
    )
    return docs


@api_router.post("/notes", response_model=FinanceNote)
async def create_note(
    input: FinanceNoteCreate,
    current_user: dict = Depends(get_current_user),
):
    title = (input.title or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="Title is required")

    amount_val = round(float(input.amount), 2) if input.amount is not None else None
    date_str = (input.date or "").strip() or datetime.now(IST).strftime("%Y-%m-%d")

    note_obj = FinanceNote(
        title=title,
        content=(input.content or "").strip(),
        amount=amount_val,
        tag=(input.tag or "General").strip() or "General",
        date=date_str,
        pinned=bool(input.pinned),
        user_email=current_user["email"],
    )
    doc = note_obj.model_dump()
    if isinstance(doc.get("timestamp"), str):
        doc["timestamp"] = datetime.fromisoformat(doc["timestamp"])
    await db.notes.insert_one(doc)
    return note_obj


@api_router.patch("/notes/{note_id}", response_model=FinanceNote)
async def update_note(
    note_id: str,
    input: FinanceNoteUpdate,
    current_user: dict = Depends(get_current_user),
):
    email_norm = (current_user.get("email") or "").strip().lower()
    note = await db.notes.find_one({"id": note_id})
    if not note:
        raise HTTPException(status_code=404, detail="Note not found")
    if note.get("user_email") and note["user_email"].strip().lower() != email_norm:
        raise HTTPException(status_code=403, detail="Not authorized to edit this note")

    updates: Dict[str, Any] = {}
    if input.title is not None:
        clean_title = input.title.strip()
        if not clean_title:
            raise HTTPException(status_code=400, detail="Title cannot be empty")
        updates["title"] = clean_title
    if input.content is not None:
        updates["content"] = input.content.strip()
    if input.clear_amount:
        updates["amount"] = None
    elif input.amount is not None:
        updates["amount"] = round(float(input.amount), 2)
    if input.tag is not None:
        updates["tag"] = input.tag.strip() or "General"
    if input.date is not None:
        updates["date"] = input.date.strip()
    if input.pinned is not None:
        updates["pinned"] = bool(input.pinned)

    if not updates:
        raise HTTPException(status_code=400, detail="No fields provided for update")

    result = await db.notes.find_one_and_update(
        {"id": note_id},
        {"$set": updates},
        return_document=ReturnDocument.AFTER,
    )
    if not result:
        raise HTTPException(status_code=404, detail="Note not found")
    result.pop("_id", None)
    if isinstance(result.get("timestamp"), str):
        try:
            result["timestamp"] = datetime.fromisoformat(result["timestamp"])
        except Exception:
            result["timestamp"] = datetime.now(timezone.utc)
    elif not isinstance(result.get("timestamp"), datetime):
        result["timestamp"] = datetime.now(timezone.utc)
    return result


@api_router.delete("/notes/{note_id}")
async def delete_note(
    note_id: str,
    current_user: dict = Depends(get_current_user),
):
    email_norm = (current_user.get("email") or "").strip().lower()
    note = await db.notes.find_one({"id": note_id})
    if not note:
        raise HTTPException(status_code=404, detail="Note not found")
    if note.get("user_email") and note["user_email"].strip().lower() != email_norm:
        raise HTTPException(status_code=403, detail="Not authorized to delete this note")
    await db.notes.delete_one({"id": note_id})
    return {"message": "Note deleted successfully"}


# include router and middleware
app.include_router(api_router)
app.include_router(auth_router)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)