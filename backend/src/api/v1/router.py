from fastapi import APIRouter
from api.v1.auth import router as auth_router
from api.v1.documents import router as documents_router
from api.v1.me import router as me_router
from api.v1.patients import router as patients_router
from api.v1.rag import router as rag_router


api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(auth_router)
api_v1_router.include_router(me_router)
api_v1_router.include_router(documents_router)
api_v1_router.include_router(patients_router)
api_v1_router.include_router(rag_router)
