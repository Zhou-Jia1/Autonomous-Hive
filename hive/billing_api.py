"""Private model invoice endpoints. CSV files are never stored in a task workspace."""
from fastapi import Depends, HTTPException, Query, Request, Response, UploadFile

from hive.billing import BillingService, CSV_HEADER, MAX_FILE_BYTES


def install_billing_routes(app, store, principal):
    billing = BillingService(store)
    root = "/api/providers/routing/billing"

    @app.get(root + "/template")
    def bill_template(user=Depends(principal)):
        return Response("\ufeff" + CSV_HEADER + "\r\n", media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="hive-invoice.csv"'})

    @app.get(root)
    def report(batch_id: str | None = None, limit: int = Query(50, ge=1, le=200),
               offset: int = Query(0, ge=0), user=Depends(principal)):
        return billing.report(user, batch_id=batch_id, limit=limit, offset=offset)

    def check_origin(request):
        # Multipart uploads can be submitted by a cross-site form. Browser
        # clients bind writes to the current user and the same origin.
        if request.cookies.get("hive_session") and "authorization" not in request.headers:
            origin = request.headers.get("origin")
            if (origin and origin != f"{request.url.scheme}://{request.url.netloc}") or (
                    not origin and not request.headers.get("x-expected-user-id")):
                raise HTTPException(403, "Submit billing requests from the signed-in page.")

    @app.post(root + "/import/{provider_id}")
    def import_bill(provider_id: str, request: Request, file: UploadFile, user=Depends(principal)):
        check_origin(request)
        return billing.import_bill(user, provider_id, file.file.read(MAX_FILE_BYTES + 1))

    @app.post(root + "/batches/{batch_id}/void")
    def void_bill(batch_id: str, request: Request, user=Depends(principal)):
        check_origin(request)
        return billing.void(user, batch_id)

