"""FastAPI dependency wiring.

Routes ask for a service; the container decides what backs it. Tests override
``get_container`` on the app to swap in fakes without touching any route.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from accountscope.config import Settings
from accountscope.container import Container
from accountscope.services.export_service import ExportService
from accountscope.services.notify_service import NotifyService
from accountscope.services.research_service import ResearchService
from accountscope.services.review_service import ReviewService
from accountscope.services.sheet_service import SheetService


def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


ContainerDep = Annotated[Container, Depends(get_container)]


def get_settings_dep(container: ContainerDep) -> Settings:
    return container.settings


def get_research_service(container: ContainerDep) -> ResearchService:
    return container.research_service


def get_review_service(container: ContainerDep) -> ReviewService:
    return container.review_service


def get_sheet_service(container: ContainerDep) -> SheetService:
    return container.sheet_service


def get_notify_service(container: ContainerDep) -> NotifyService:
    return container.notify_service


def get_export_service(container: ContainerDep) -> ExportService:
    return container.export_service


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
ResearchDep = Annotated[ResearchService, Depends(get_research_service)]
ReviewDep = Annotated[ReviewService, Depends(get_review_service)]
SheetDep = Annotated[SheetService, Depends(get_sheet_service)]
NotifyDep = Annotated[NotifyService, Depends(get_notify_service)]
ExportDep = Annotated[ExportService, Depends(get_export_service)]
