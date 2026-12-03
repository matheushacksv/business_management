from ninja import File, Query, Router
from ninja.files import UploadedFile
from ninja.pagination import PageNumberPagination, paginate

from api.schemas.assets_dto import AssetFacetsOut, AssetFilters, AssetImportOut, AssetIn, AssetOut, AssetSummaryOut
from apps.assets import services
from apps.users.permissions import CHANGE, CREATE, DELETE, VIEW, require_permission

router = Router(tags=['Assets'])


@router.get('/assets', response=list[AssetOut])
@paginate(PageNumberPagination, page_size=100)
@require_permission('assets', VIEW)
def list_assets_endpoint(request, filters: Query[AssetFilters]):
    return services.list_assets_service(**filters.dict())


@router.get('/assets/summary', response=AssetSummaryOut)
@require_permission('assets', VIEW)
def asset_summary_endpoint(request, filters: Query[AssetFilters]):
    return services.asset_summary_service(**filters.dict())


@router.post('/assets', response={201: AssetOut})
@require_permission('assets', CREATE)
def create_asset_endpoint(request, data: AssetIn):
    return 201, services.create_asset_service(user=request.user, **data.dict())


@router.get('/assets/facets', response=AssetFacetsOut)
@require_permission('assets', VIEW)
def asset_facets_endpoint(request):
    return services.asset_facets_service()


@router.post('/assets/import', response=AssetImportOut)
@require_permission('assets', CREATE)
def import_assets_endpoint(request, file: File[UploadedFile]):
    return services.import_assets_service(user=request.user, file=file)


@router.put('/assets/{asset_id}', response=AssetOut)
@require_permission('assets', CHANGE)
def update_asset_endpoint(request, asset_id: int, data: AssetIn):
    return services.update_asset_service(user=request.user, asset_id=asset_id, **data.dict())


@router.delete('/assets/{asset_id}', response={204: None})
@require_permission('assets', DELETE)
def delete_asset_endpoint(request, asset_id: int):
    services.delete_asset_service(user=request.user, asset_id=asset_id)
    return 204, None
