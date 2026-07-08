import os
import re
import uuid

import jwt
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from models.upload import UploadRequest
from services.s3_service import s3
from jwt import PyJWKClient

app = FastAPI(
    title="ArchivaCloud P-08"
)

# CORS para React
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173"
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["*"],
)

MAX_FILE_SIZE = 18 * 1024 * 1024

ALLOWED_EXTENSIONS = {
    ".docx",
    ".pptx",
}

ALLOWED_CONTENT_TYPES = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}

UPLOAD_PREFIX = "uploads/"

AWS_REGION = os.getenv("AWS_REGION")
COGNITO_POOL_ID = os.getenv("COGNITO_POOL_ID")
COGNITO_APP_CLIENT_ID = os.getenv("COGNITO_APP_CLIENT_ID")
COGNITO_ISSUER = (
    f"https://cognito-idp.{AWS_REGION}.amazonaws.com/{COGNITO_POOL_ID}"
    if AWS_REGION and COGNITO_POOL_ID
    else None
)
COGNITO_JWKS_URL = (
    f"https://cognito-idp.{AWS_REGION}.amazonaws.com/{COGNITO_POOL_ID}/.well-known/jwks.json"
    if AWS_REGION and COGNITO_POOL_ID
    else None
)

jwks_client = PyJWKClient(COGNITO_JWKS_URL) if COGNITO_JWKS_URL else None
bearer_scheme = HTTPBearer(auto_error=False)


def verify_jwt(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
):
    if not credentials or not credentials.credentials:
        raise HTTPException(
            status_code=401,
            detail="Falta el token de autorizacion",
        )

    if not jwks_client or not COGNITO_ISSUER or not COGNITO_APP_CLIENT_ID:
        raise HTTPException(
            status_code=500,
            detail="Configuracion de Cognito incompleta",
        )

    try:
        signing_key = jwks_client.get_signing_key_from_jwt(credentials.credentials)
        payload = jwt.decode(
            credentials.credentials,
            signing_key.key,
            algorithms=["RS256"],
            issuer=COGNITO_ISSUER,
            options={"verify_aud": False},
        )

        token_use = payload.get("token_use")
        if token_use == "access":
            if payload.get("client_id") != COGNITO_APP_CLIENT_ID:
                raise HTTPException(
                    status_code=401,
                    detail="Token invalido o expirado",
                )
        elif token_use == "id":
            if payload.get("aud") != COGNITO_APP_CLIENT_ID:
                raise HTTPException(
                    status_code=401,
                    detail="Token invalido o expirado",
                )
        else:
            raise HTTPException(
                status_code=401,
                detail="Token invalido o expirado",
            )

        return payload
    except HTTPException:
        raise
    except jwt.PyJWTError as error:
        raise HTTPException(
            status_code=401,
            detail="Token invalido o expirado",
        ) from error


def sanitize_file_name(file_name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]", "_", file_name.strip())


def get_file_extension(file_name: str) -> str:
    if "." not in file_name or file_name.startswith("."):
        raise HTTPException(
            status_code=400,
            detail="Tipo de archivo no permitido",
        )

    return "." + file_name.rsplit(".", 1)[-1].lower()


@app.get("/")
def inicio():
    return {
        "mensaje": "ArchivaCloud funcionando"
    }


@app.get("/healthz")
def health():
    return {
        "status": "ok"
    }


@app.post("/api/upload/presigned-url")
def get_presigned_url(data: UploadRequest, user=Depends(verify_jwt)):

    extension = get_file_extension(data.fileName)

    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Tipo de archivo no permitido"
        )

    if data.fileSize > MAX_FILE_SIZE:
        raise HTTPException(
            status_code=400,
            detail="El archivo supera los 18 MB permitidos"
        )

    safe_name = sanitize_file_name(data.fileName)
    unique_key = f"{UPLOAD_PREFIX}{uuid.uuid4()}-{safe_name}"
    forced_content_type = ALLOWED_CONTENT_TYPES[extension]

    presigned_url = s3.generate_presigned_url(
        "put_object",
        Params={
            "Bucket": os.getenv("S3_BUCKET"),
            "Key": unique_key,
            "ContentType": forced_content_type,
        },
        ExpiresIn=300,
    )

    return {
        "presignedUrl": presigned_url,
        "key": unique_key,
        "contentType": forced_content_type,
    }


@app.get("/api/files")
def list_files(user=Depends(verify_jwt)):

    response = s3.list_objects_v2(
        Bucket=os.getenv("S3_BUCKET"),
        Prefix=UPLOAD_PREFIX,
    )

    contents = response.get("Contents", [])

    files = []

    for obj in contents:

        url = s3.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": os.getenv("S3_BUCKET"),
                "Key": obj["Key"]
            },
            ExpiresIn=3600
        )

        files.append({
            "key": obj["Key"],
            "size": obj["Size"],
            "lastModified": obj["LastModified"],
            "url": url
        })

    return files


@app.delete("/api/files/{file_key:path}")
def delete_file(file_key: str, user=Depends(verify_jwt)):

    if not file_key.startswith(UPLOAD_PREFIX) or file_key == UPLOAD_PREFIX:
        raise HTTPException(
            status_code=400,
            detail="Key invalida",
        )

    s3.delete_object(
        Bucket=os.getenv("S3_BUCKET"),
        Key=file_key
    )

    return {
        "message": "Archivo eliminado"
    }