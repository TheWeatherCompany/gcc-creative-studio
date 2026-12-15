# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.


import logging

from fastapi import Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.common.base_repository import BaseRepository
from src.common.dto.pagination_response_dto import PaginationResponseDto
from src.database import get_db
from src.users.dto.user_search_dto import UserSearchDto
from src.users.user_model import User, UserModel


logger = logging.getLogger(__name__)


class UserRepository(BaseRepository[User, UserModel]):
    """Handles all database operations for the User table."""

    def __init__(self, db: AsyncSession = Depends(get_db)):
        super().__init__(model=User, schema=UserModel, db=db)

    async def get_by_email(
        self,
        email: str,
        include_deleted: bool = False,
    ) -> UserModel | None:
        """Finds a single user by their email address, ignoring case.

        Case-insensitive on purpose. Addresses are not case-sensitive in
        practice, but the unique index on `email` compares exact strings, so
        an exact match here would happily let one person exist twice under
        two spellings. Matching on lower() also picks up rows written before
        addresses were normalised on the way in.

        Duplicates that already exist are reported rather than raised on:
        MultipleResultsFound during a login would read as a total outage,
        when the correct response is to merge two rows out of hours.

        include_deleted lets the soft-deleted row through the global filter
        (src/common/events.py). Live rows sort first, so a deleted spelling
        never shadows an active account, and only a second live row counts
        as a duplicate.
        """
        result = await self.db.execute(
            select(self.model)
            .where(func.lower(self.model.email) == email.strip().lower())
            .order_by(self.model.deleted_at.is_(None).desc(), self.model.id)
            .execution_options(include_deleted=include_deleted),
        )
        users = result.scalars().all()
        if not users:
            return None
        if len(users) > 1 and users[1].deleted_at is None:
            logger.warning(
                "%d rows share the address %s under different spellings. "
                "Using the oldest, id=%s; the duplicates need merging.",
                len(users),
                email,
                users[0].id,
            )
        return self.schema.model_validate(users[0])

    async def query(
        self,
        search_dto: UserSearchDto,
    ) -> PaginationResponseDto[UserModel]:
        """Performs a paginated query that includes the total document count."""
        # 1. Start with select
        query = select(self.model).execution_options(
            include_deleted=search_dto.include_deleted
        )

        # 2. Apply filters
        if search_dto.email:
            query = query.where(self.model.email.ilike(f"%{search_dto.email}%"))

        if search_dto.role:
            query = query.where(
                self.model.roles.contains([search_dto.role.value])
            )

        # Count total documents matching filters
        count_query = query.with_only_columns(func.count(self.model.id))
        count_result = await self.db.execute(count_query)
        total_count = count_result.scalar_one()

        # 3. Add ordering and pagination
        # Default ordering by created_at DESC
        query = query.order_by(self.model.created_at.desc())

        # Offset-based pagination
        query = query.offset(search_dto.offset).limit(search_dto.limit)

        # 4. Execute
        result = await self.db.execute(query)
        users = result.scalars().all()

        user_data = [self.schema.model_validate(user) for user in users]

        # 5. Determine next cursor (offset)
        # Calculate pagination metadata
        page = (search_dto.offset // search_dto.limit) + 1
        page_size = search_dto.limit
        total_pages = (total_count + page_size - 1) // page_size

        return PaginationResponseDto[UserModel](
            count=total_count,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
            data=user_data,
        )
