# backend/auth.py
import os
import re
from datetime import datetime, timedelta
from typing import Optional



from fastapi import APIRouter, Depends, HTTPException, status, Request
from fastapi.security import OAuth2PasswordRequestForm, OAuth2PasswordBearer
from pydantic import BaseModel
from passlib.context import CryptContext
from jose import jwt, JWTError
from motor.motor_asyncio import AsyncIOMotorDatabase

# load env values
SECRET_KEY = os.getenv("SECRET_KEY", "changeme")
ALGORITHM = os.getenv("ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60"))

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Pydantic models
class UserIn(BaseModel):
    email: str
    password: str
    full_name: Optional[str] = None

class UserOut(BaseModel):
    email: str
    full_name: Optional[str] = None

class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int

# helper functions
def verify_password(plain_password, hashed_password):
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password):
    return pwd_context.hash(password)

def create_access_token(data: dict, expires_delta: Optional[timedelta] = None):
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt, int((expire - datetime.utcnow()).total_seconds())

# Dependency to get DB (you can import your db object instead)
async def get_db(request: Request):
    db = getattr(request.app.state, "db", None)
    if db is None:
        raise HTTPException(status_code=500, detail="Database connection not initialized")
    return db

# register endpoint (supports both email addresses and usernames)
@router.post("/register", response_model=UserOut)
async def register(user: UserIn, db: AsyncIOMotorDatabase = Depends(get_db)):
    identifier = (user.email or "").strip()
    if len(identifier) < 3:
        raise HTTPException(
            status_code=400,
            detail="Username or email must be at least 3 characters long",
        )
    if any(ch.isspace() for ch in identifier):
        raise HTTPException(
            status_code=400,
            detail="Username or email cannot contain spaces",
        )
    if not user.password or len(user.password) < 4:
        raise HTTPException(
            status_code=400,
            detail="Password must be at least 4 characters long",
        )

    users_col = db.users
    existing = await users_col.find_one({
        "$or": [
            {"email": identifier},
            {"email": {"$regex": f"^{re.escape(identifier)}$", "$options": "i"}},
        ]
    })
    if existing:
        raise HTTPException(status_code=400, detail="Username or email already registered")

    hashed = get_password_hash(user.password)
    clean_name = user.full_name.strip() if user.full_name else None
    doc = {"email": identifier, "password": hashed, "full_name": clean_name}
    await users_col.insert_one(doc)
    return {"email": identifier, "full_name": clean_name}

# login endpoint (OAuth2PasswordRequestForm compatible)
@router.post("/login", response_model=Token)
async def login(form_data: OAuth2PasswordRequestForm = Depends(), db: AsyncIOMotorDatabase = Depends(get_db)):
    users_col = db.users
    clean_username = (form_data.username or "").strip()
    user_doc = await users_col.find_one({"email": clean_username})
    if not user_doc and clean_username:
        user_doc = await users_col.find_one(
            {"email": {"$regex": f"^{re.escape(clean_username)}$", "$options": "i"}}
        )
    if not user_doc:
        raise HTTPException(status_code=400, detail="Incorrect username or password")
    if not verify_password(form_data.password, user_doc.get("password")):
        raise HTTPException(status_code=400, detail="Incorrect username or password")

    token_payload = {"sub": user_doc["email"]}
    token, expires_seconds = create_access_token(token_payload, expires_delta=timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    return {"access_token": token, "token_type": "bearer", "expires_in": expires_seconds}

# helper to get current user
async def get_current_user(token: str = Depends(oauth2_scheme), db: AsyncIOMotorDatabase = Depends(get_db)):
    credentials_exception = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Could not validate credentials",
                                          headers={"WWW-Authenticate": "Bearer"})
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        email: str = payload.get("sub")
        if email is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    user_doc = await db.users.find_one({"email": email})
    if user_doc is None:
        raise credentials_exception
    # return simple dict or Pydantic model
    return user_doc

# change password request model
class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str

@router.post("/change-password")
async def change_password(req_data: ChangePasswordRequest, current_user: dict = Depends(get_current_user), db: AsyncIOMotorDatabase = Depends(get_db)):
    user_with_pw = await db.users.find_one({"email": current_user["email"]})
    if not user_with_pw or not verify_password(req_data.old_password, user_with_pw.get("password")):
        raise HTTPException(status_code=400, detail="Incorrect old password")
    new_hashed = get_password_hash(req_data.new_password)
    await db.users.update_one(
        {"email": current_user["email"]},
        {"$set": {"password": new_hashed}}
    )
    return {"message": "Password updated successfully"}
