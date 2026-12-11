from fastapi import APIRouter, UploadFile, File, Form, HTTPException, Depends
from pydantic import BaseModel
from typing import Optional, List
from app import runtime
from app.auth import AuthorizedUser
from datetime import datetime, timezone
from app.libs.database import db_connection
from app.libs.rbac import check_user_has_any_role
from app.libs.data_room_emails import send_new_document_notification
from app.libs.data_room_links import link_opens_for_investor
import re

async def require_data_room_admin(user: AuthorizedUser):
    if not await check_user_has_any_role(user.sub, ['super_admin','admin','staff','back_office']):
        raise HTTPException(403, 'Administrator or staff access is required for data-room maintenance.')

router = APIRouter(prefix="/data-room/admin", dependencies=[Depends(require_data_room_admin)])

class DriveDocumentLink(BaseModel):
    document_name: str
    document_group: str
    file_url: str
    source_file_id: str | None = None
    category_id: int | None = None
    version: str
    description: str | None = None
    visibility: str = 'investor'
    status: str = 'review'
    is_required_for_license: bool = False

@router.post('/drive-links')
async def register_drive_link(item: DriveDocumentLink, user: AuthorizedUser):
    """Register a Drive file version; publication requires an explicit review."""
    from urllib.parse import urlparse
    host = (urlparse(item.file_url).hostname or '').lower()
    if host not in ('drive.google.com', 'docs.google.com', 'onedrive.live.com', '1drv.ms') and not host.endswith('.sharepoint.com'):
        raise HTTPException(400, 'Use a Google Drive or OneDrive file link.')
    if urlparse(item.file_url).scheme != 'https':
        raise HTTPException(400, 'Document links must use HTTPS.')
    if item.visibility not in ('investor', 'admin') or item.status not in ('review', 'active'):
        raise HTTPException(400, 'Choose a valid visibility and publication status.')
    if item.status == 'active' and not await check_user_has_any_role(user.sub, ['admin','super_admin']):
        raise HTTPException(403, 'An administrator must publish investor documents.')
    if not item.document_name.strip() or not item.document_group.strip() or not item.version.strip():
        raise HTTPException(400, 'Name, document group and version are required.')
    async with db_connection() as conn:
        async with conn.transaction():
            if item.source_file_id and await conn.fetchval('SELECT 1 FROM data_room_documents WHERE source_file_id=$1', item.source_file_id):
                raise HTTPException(409, 'This file is already registered. Add a new file for a new version.')
            if item.status == 'active':
                await conn.execute("UPDATE data_room_documents SET is_current=false WHERE document_group=$1 AND is_current=true", item.document_group)
            row = await conn.fetchrow('''INSERT INTO data_room_documents
                (category_id,document_name,document_group,file_url,source_file_id,version,
                 description,visibility,status,is_current,is_required_for_license,uploaded_by)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)
                RETURNING id,status,is_current''', item.category_id,item.document_name.strip(),
                item.document_group.strip(),item.file_url,item.source_file_id,item.version.strip(),
                item.description,item.visibility,item.status,item.status=='active',
                item.is_required_for_license,user.sub)
    return dict(row)

# ============= Models =============

class CategoryCreate(BaseModel):
    category_name: str
    description: Optional[str] = None
    display_order: int = 0
    parent_category_id: Optional[int] = None

class CategoryResponse(BaseModel):
    id: int
    category_name: str
    description: Optional[str]
    display_order: int
    parent_category_id: Optional[int]
    created_at: str

class CategoryUpdate(BaseModel):
    category_name: Optional[str] = None
    description: Optional[str] = None
    display_order: Optional[int] = None

class DocumentUploadResponse(BaseModel):
    id: int
    document_name: str
    file_url: str
    category_id: Optional[int]
    uploaded_at: str

class DocumentResponse(BaseModel):
    id: int
    category_id: Optional[int]
    category_name: Optional[str]
    document_name: str
    file_url: str
    file_size: Optional[int]
    uploaded_by: str
    uploaded_at: str
    version: str
    status: str
    description: Optional[str]
    is_required_for_license: bool

class DocumentUpdate(BaseModel):
    document_name: Optional[str] = None
    category_id: Optional[int] = None
    description: Optional[str] = None
    status: Optional[str] = None
    is_required_for_license: Optional[bool] = None
    version: Optional[str] = None

class DocumentListResponse(BaseModel):
    documents: List[DocumentResponse]
    total: int

# ============= Category Endpoints =============

@router.get("/categories")
async def list_categories(user: AuthorizedUser) -> List[CategoryResponse]:
    """List all document categories (admin only)"""
    async with db_connection() as conn:
        rows = await conn.fetch("""
            SELECT id, category_name, description, display_order, 
                   parent_category_id, created_at
            FROM data_room_categories c
            WHERE COALESCE((to_jsonb(c)->>'is_active')::boolean,true)
            ORDER BY display_order, category_name
        """)
        
        return [
            CategoryResponse(
                id=row['id'],
                category_name=row['category_name'],
                description=row['description'],
                display_order=row['display_order'],
                parent_category_id=row['parent_category_id'],
                created_at=row['created_at'].isoformat()
            )
            for row in rows
        ]

@router.post("/categories")
async def create_category(category: CategoryCreate, user: AuthorizedUser) -> CategoryResponse:
    """Create a new document category (admin only)"""
    async with db_connection() as conn:
        row = await conn.fetchrow("""
            INSERT INTO data_room_categories 
            (category_name, description, display_order, parent_category_id)
            VALUES ($1, $2, $3, $4)
            RETURNING id, category_name, description, display_order, 
                      parent_category_id, created_at
        """, category.category_name, category.description, 
             category.display_order, category.parent_category_id)
        
        return CategoryResponse(
            id=row['id'],
            category_name=row['category_name'],
            description=row['description'],
            display_order=row['display_order'],
            parent_category_id=row['parent_category_id'],
            created_at=row['created_at'].isoformat()
        )

@router.put("/categories/{category_id}")
async def update_category(
    category_id: int,
    update: CategoryUpdate,
    user: AuthorizedUser
) -> CategoryResponse:
    """Update a document category (admin only)"""
    async with db_connection() as conn:
        # Build update query dynamically
        updates = []
        params = []
        param_count = 1
        
        if update.category_name is not None:
            updates.append(f"category_name = ${param_count}")
            params.append(update.category_name)
            param_count += 1
        
        if update.description is not None:
            updates.append(f"description = ${param_count}")
            params.append(update.description)
            param_count += 1
        
        if update.display_order is not None:
            updates.append(f"display_order = ${param_count}")
            params.append(update.display_order)
            param_count += 1
        
        if not updates:
            raise HTTPException(status_code=400, detail="No fields to update")
        
        params.append(category_id)
        
        query = f"""
            UPDATE data_room_categories
            SET {', '.join(updates)}
            WHERE id = ${param_count}
            RETURNING id, category_name, description, display_order, 
                      parent_category_id, created_at
        """
        
        row = await conn.fetchrow(query, *params)
        
        if not row:
            raise HTTPException(status_code=404, detail="Category not found")
        
        return CategoryResponse(
            id=row['id'],
            category_name=row['category_name'],
            description=row['description'],
            display_order=row['display_order'],
            parent_category_id=row['parent_category_id'],
            created_at=row['created_at'].isoformat()
        )

@router.delete("/categories/{category_id}")
async def delete_category(category_id: int, user: AuthorizedUser):
    """Keep referenced categories; archive through reference settings instead."""
    raise HTTPException(409, 'Archive this category in Reference settings. Existing document links are preserved.')

# ============= Document Endpoints =============

@router.post("/documents")
async def upload_data_room_document(user: AuthorizedUser):
    """File bytes are not stored by this catalogue."""
    raise HTTPException(410, 'Register a reviewed Google Drive link in the data room instead.')

@router.get("/documents")
async def list_documents(
    user: AuthorizedUser,
    category_id: Optional[int] = None,
    status: str = "active"
) -> DocumentListResponse:
    """List all documents (admin only)"""
    async with db_connection() as conn:
        query = """
            SELECT d.id, d.category_id, c.category_name, d.document_name,
                   d.file_url, d.file_size, d.uploaded_by, d.uploaded_at,
                   d.version, d.status, d.description, d.is_required_for_license
            FROM data_room_documents d
            LEFT JOIN data_room_categories c ON d.category_id = c.id
            WHERE d.status = $1
        """
        params = [status]
        
        if category_id:
            query += " AND d.category_id = $2"
            params.append(category_id)
        
        query += " ORDER BY d.uploaded_at DESC"
        
        rows = await conn.fetch(query, *params)
        
        documents = [
            DocumentResponse(
                id=row['id'],
                category_id=row['category_id'],
                category_name=row['category_name'],
                document_name=row['document_name'],
                file_url=row['file_url'],
                file_size=row['file_size'],
                uploaded_by=row['uploaded_by'],
                uploaded_at=row['uploaded_at'].isoformat(),
                version=row['version'],
                status=row['status'],
                description=row['description'],
                is_required_for_license=row['is_required_for_license']
            )
            for row in rows
        ]
        
        return DocumentListResponse(
            documents=documents,
            total=len(documents)
        )

@router.post('/documents/{document_id}/publish')
async def publish_drive_document(document_id: int, user: AuthorizedUser):
    if not await check_user_has_any_role(user.sub, ['admin','super_admin']):
        raise HTTPException(403, 'An administrator must publish investor documents.')
    async with db_connection() as conn:
        async with conn.transaction():
            row = await conn.fetchrow('SELECT document_group,status,file_url FROM data_room_documents WHERE id=$1 FOR UPDATE', document_id)
            if not row or row['status'] == 'deleted':
                raise HTTPException(404, 'Document not found.')
            if not await link_opens_for_investor(row['file_url']):
                raise HTTPException(409, 'This source link requires a separate sign-in. Create an investor-readable link, update the document, then publish.')
            await conn.execute('UPDATE data_room_documents SET is_current=false WHERE document_group=$1', row['document_group'])
            await conn.execute("UPDATE data_room_documents SET status='active',is_current=true,updated_at=now() WHERE id=$1", document_id)
    return {'id': document_id, 'status': 'active', 'is_current': True}


@router.get('/documents/{document_id}/link-check')
async def check_document_link(document_id: int, user: AuthorizedUser):
    async with db_connection() as conn:
        row = await conn.fetchrow('SELECT file_url FROM data_room_documents WHERE id=$1 AND status<>\'deleted\'', document_id)
    if not row:
        raise HTTPException(404, 'Document not found.')
    accessible = await link_opens_for_investor(row['file_url'])
    return {'accessible': accessible, 'message': ('Link opens without the owner session.' if accessible
            else 'Link requires a separate sign-in. Repair sharing before publication.')}

@router.put("/documents/{document_id}")
async def update_document(
    document_id: int,
    update: DocumentUpdate,
    user: AuthorizedUser
) -> DocumentResponse:
    """Update document metadata (admin only)"""
    if update.status is not None and update.status not in ('review','active','archived'):
        raise HTTPException(400, 'Invalid document status.')
    if update.status == 'active':
        raise HTTPException(409, 'Publish the reviewed document through the publication action.')
    async with db_connection() as conn:
        # Build update query dynamically
        updates = []
        params = []
        param_count = 1
        
        if update.document_name is not None:
            updates.append(f"document_name = ${param_count}")
            params.append(update.document_name)
            param_count += 1
        
        if update.category_id is not None:
            updates.append(f"category_id = ${param_count}")
            params.append(update.category_id)
            param_count += 1
        
        if update.description is not None:
            updates.append(f"description = ${param_count}")
            params.append(update.description)
            param_count += 1
        
        if update.status is not None:
            updates.append('is_current = false')
            updates.append(f"status = ${param_count}")
            params.append(update.status)
            param_count += 1
        
        if update.is_required_for_license is not None:
            updates.append(f"is_required_for_license = ${param_count}")
            params.append(update.is_required_for_license)
            param_count += 1
        
        if update.version is not None:
            updates.append(f"version = ${param_count}")
            params.append(update.version)
            param_count += 1
        
        if not updates:
            raise HTTPException(status_code=400, detail="No fields to update")
        
        updates.append("updated_at = CURRENT_TIMESTAMP")
        params.append(document_id)
        
        query = f"""
            UPDATE data_room_documents
            SET {', '.join(updates)}
            WHERE id = ${param_count}
            RETURNING id, category_id, document_name, file_url, file_size,
                      uploaded_by, uploaded_at, version, status, description,
                      is_required_for_license
        """
        
        row = await conn.fetchrow(query, *params)
        
        if not row:
            raise HTTPException(status_code=404, detail="Document not found")
        
        # Get category name
        category_name = None
        if row['category_id']:
            cat_row = await conn.fetchrow(
                "SELECT category_name FROM data_room_categories WHERE id = $1",
                row['category_id']
            )
            if cat_row:
                category_name = cat_row['category_name']
        
        return DocumentResponse(
            id=row['id'],
            category_id=row['category_id'],
            category_name=category_name,
            document_name=row['document_name'],
            file_url=row['file_url'],
            file_size=row['file_size'],
            uploaded_by=row['uploaded_by'],
            uploaded_at=row['uploaded_at'].isoformat(),
            version=row['version'],
            status=row['status'],
            description=row['description'],
            is_required_for_license=row['is_required_for_license']
        )

@router.delete("/documents/{document_id}")
async def delete_data_room_document(document_id: int, user: AuthorizedUser):
    """Delete a document (admin only) - soft delete by setting status to 'deleted'"""
    async with db_connection() as conn:
        result = await conn.execute("""
            UPDATE data_room_documents
            SET status = 'deleted', updated_at = CURRENT_TIMESTAMP
            WHERE id = $1 AND status != 'deleted'
        """, document_id)
        
        if result == "UPDATE 0":
            raise HTTPException(status_code=404, detail="Document not found or already deleted")
        
        return {"message": "Document deleted successfully"}
