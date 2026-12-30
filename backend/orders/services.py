from .models import CartItem

def get_user_cart_category_and_product_ids(user):
    """
    Returns a tuple of (category_ids_set, product_ids_set)
    representing the categories and products currently in the user's cart.
    Used by catalog recommendations to avoid direct cross-domain imports in views.
    Executed as a fast single-database query without model overhead.
    """
    if not user.is_authenticated:
        return set(), set()
        
    rows = CartItem.objects.filter(cart__user=user).values_list('product__category_id', 'product_id')
    category_ids = {r[0] for r in rows if r[0] is not None}
    product_ids = {r[1] for r in rows if r[1] is not None}
    return category_ids, product_ids
