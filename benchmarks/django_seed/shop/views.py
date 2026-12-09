from django.http import JsonResponse

from shop.models import Product


def list_products(request):
    """Return every active product as JSON."""
    products = Product.objects.filter(active=True).order_by("name")
    payload = [{"id": p.id, "name": p.name, "price": str(p.price)} for p in products]
    return JsonResponse({"products": payload})
