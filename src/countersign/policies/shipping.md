# Shipping

## Late delivery
If an order arrived more than 3 days after its promised date and the customer complains about it,
give a store credit of 200 rupees, once per order. For 3 days or fewer there is no credit.

## Missing parcels
If an order is shipped but still not delivered more than 10 days after its promised date, treat it
as lost. Escalate with the category `lost_parcel`. Do not refund it yourself. Before that point, ask
the customer to wait.

## Shipping fee
The shipping fee is not refunded on returns.
