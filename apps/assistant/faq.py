"""
Answers shown on the storefront's FAQ page (`components/storefront/info-views.tsx`). Keep both in
step. Delivery charges, payment methods and contact details are not here: the assistant reads
those live from the store settings.
"""

FAQ = [
    (
        "Are the products genuine?",
        "Yes. We source from authorised distributors and official channels, and each product page "
        "states its warranty.",
    ),
    (
        "How long does delivery take?",
        "Usually 1-2 days inside Dhaka and 2-5 days outside Dhaka after confirmation. We deliver to "
        "all 64 districts.",
    ),
    (
        "How do returns work?",
        "Contact us within 7 days of delivery for defective, damaged or wrong items.",
    ),
    (
        "How do I claim warranty?",
        "Bring or courier the product with its box and invoice. Physical and liquid damage is not covered.",
    ),
    (
        "Can I order on WhatsApp?",
        "Yes. Every product page has an Order on WhatsApp button that pre-fills the product details.",
    ),
    (
        "How do I track my order?",
        "Open Track order (/track-order) and enter the order number and the phone number used at "
        "checkout. Signed-in customers see all their orders under Order history (/account/orders).",
    ),
    (
        "Can I cancel my order?",
        "A signed-in customer can cancel an order from Order history (/account/orders) while it is still "
        "Pending. After that, contact us.",
    ),
]
