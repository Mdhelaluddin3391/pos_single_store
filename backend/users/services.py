from .models import WishlistItem

def get_user_wishlist_category_and_product_ids(user):
    """
    Returns a tuple of (category_ids_set, product_ids_set)
    representing the categories and products in the user's wishlist.
    Used by catalog recommendations to avoid direct cross-domain imports in views.
    Executed as a fast single-database query without model overhead.
    """
    if not user.is_authenticated:
        return set(), set()
        
    rows = WishlistItem.objects.filter(user=user).values_list('product__category_id', 'product_id')
    category_ids = {r[0] for r in rows if r[0] is not None}
    product_ids = {r[1] for r in rows if r[1] is not None}
    return category_ids, product_ids

def get_user_address(user, address_id):
    """
    Fetches a user's address by ID.
    Returns the Address object if it exists and belongs to the user, else None.
    """
    from .models import Address
    try:
        return Address.objects.get(id=address_id, user=user)
    except Address.DoesNotExist:
        return None
