from fastapi import APIRouter
from Domain import UserCreateDTO, UserVO
from typing import Annotated
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from Service import UserServiceDep
from fastapi.security import OAuth2PasswordRequestForm
from Core.security import CurrentUser
# 相当于 Spring 的 @RestController + @RequestMapping("/users")
router = APIRouter(prefix="/users", tags=["用户管理"])

@router.get("/{user_id}", response_model=UserVO)
async def get_user(user_id: UUID, current_user: CurrentUser, user_service: UserServiceDep):
    if current_user["user_id"] != user_id:
        raise HTTPException(status_code=403, detail="只能查看自己的用户信息")
    return await user_service.get_user_detail(user_id)

@router.post("/", response_model=UserVO)
async def create_user(dto: UserCreateDTO, current_user: CurrentUser, user_service: UserServiceDep):
    return await user_service.register_user(dto)
# 使用 OAuth2PasswordRequestForm 接收 username/password，兼容标准 OAuth2 与 Swagger 调试
@router.post("/login")
async def login(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    user_service: UserServiceDep,
):
    return await user_service.login(form_data.username, form_data.password)
