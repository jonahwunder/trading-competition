import asyncio
from client import TradingClient

# ============================================================
# SETTINGS — tweak these tomorrow if needed
# ============================================================

API_KEY = "YOUR_KEY"       # Fill in tomorrow
HOST    = "wss://<host>/ws" # Fill in tomorrow

SECURITY_ID = 1            # The currency pair we're trading

SPREAD      = 2            # We quote midprice-2 to buy, midprice+2 to sell
                           # Wider = safer but fewer trades
                           # Narrower = more trades but more risk

QUANTITY    = 5            # How many units per order

MAX_POSITION = 20          # If we hold more than this, stop buying
                           # If we are short more than this, stop selling

SKEW_FACTOR = 1            # How aggressively to skew quotes based on position
                           # 1 = mild skew, 2 = aggressive skew
                           # Example with SKEW_FACTOR=1 and position=+10 (long):
                           #   Normal:  bid at mid-2, ask at mid+2
                           #   Skewed:  bid at mid-3, ask at mid+1  (leaning to sell)

# ============================================================
# SETUP — don't touch this
# ============================================================

client = TradingClient(api_key=API_KEY, host=HOST)

# Our local view of the order book
book = {"bids": {}, "asks": {}}

# Track our active quotes so we can cancel them when price moves
# Stores order_id for our current bid and ask
current_bid_id = None
current_ask_id = None

# Track the last midprice we quoted at — so we don't spam cancel/repost
last_quoted_mid = None

# Track our current position so on_delta always knows it
current_position = 0

# ============================================================
# ON DELTA — fires every time the order book changes
# This is our market data feed
# ============================================================

@client.on_delta
async def handle_delta(delta):
    global current_bid_id, current_ask_id, last_quoted_mid

    # Only act on our security
    if delta.security_id != SECURITY_ID:
        return

    # Update our local book
    for price, qty in delta.bids:
        if qty == 0:
            book["bids"].pop(price, None)
        else:
            book["bids"][price] = qty
    for price, qty in delta.asks:
        if qty == 0:
            book["asks"].pop(price, None)
        else:
            book["asks"][price] = qty

    # If there's no midprice (one side of book is empty), do nothing
    if delta.midprice is None:
        print("No midprice yet, waiting...")
        return

    mid = delta.midprice
    print(f"Midprice: {mid}")

    # If midprice hasn't moved, no need to re-quote
    if mid == last_quoted_mid:
        return

    # Midprice moved — cancel old quotes and repost at new prices
    await cancel_existing_orders()
    await post_quotes(mid)
    last_quoted_mid = mid


# ============================================================
# ON FILL — fires when one of our orders is filled or cancelled
# This tells us our current cash and position
# ============================================================

@client.on_fill
async def handle_fill(state):
    global current_position
    current_position = state.positions.get(SECURITY_ID, 0)
    print(f"Fill event — Balance: {state.balance} | Position: {current_position}")

    # After a fill, repost quotes based on current midprice
    # (We repost from on_delta too, but fills can happen between deltas)
    if last_quoted_mid is not None:
        await cancel_existing_orders()
        await post_quotes(last_quoted_mid)


# ============================================================
# HELPERS
# ============================================================

async def cancel_existing_orders():
    """Cancel our current bid and ask if they exist."""
    global current_bid_id, current_ask_id

    for order_id, label in [(current_bid_id, "bid"), (current_ask_id, "ask")]:
        if order_id is not None:
            try:
                await client.cancel(order_id)
                print(f"Cancelled {label} order {order_id}")
            except Exception as e:
                # 404 means it was already filled — that's fine
                print(f"Could not cancel {label} {order_id}: {getattr(e, 'message', str(e))}")

    current_bid_id = None
    current_ask_id = None


async def post_quotes(mid):
    """Post a new bid and ask around the midprice, skewed by current position."""
    global current_bid_id, current_ask_id

    # Inventory skewing:
    # If we're long (positive position), skew quotes down to encourage selling
    # If we're short (negative position), skew quotes up to encourage buying
    # Skew grows proportionally with how close we are to MAX_POSITION
    skew = int(SKEW_FACTOR * current_position / MAX_POSITION * SPREAD)
    bid_price = mid - SPREAD - skew
    ask_price = mid + SPREAD - skew

    print(f"Quoting — Position: {current_position} | Skew: {skew} | "
          f"Bid: {bid_price} | Ask: {ask_price}")

    # Don't post negative or zero prices
    if bid_price <= 0:
        print("Bid price would be <= 0, skipping")
        return

    # POST BID (buy order) — unless we're already too long
    if current_position < MAX_POSITION:
        try:
            current_bid_id = await client.buy(
                security_id=SECURITY_ID,
                price=bid_price,
                quantity=QUANTITY
            )
            print(f"Posted bid at {bid_price} for {QUANTITY} units")
        except Exception as e:
            if hasattr(e, 'wait_ms'):
                print(f"Rate limited, waiting {e.wait_ms}ms")
                await asyncio.sleep(e.wait_ms / 1000)
            else:
                print(f"Bid failed: {getattr(e, 'message', str(e))}")
    else:
        print(f"Position {current_position} >= MAX_POSITION {MAX_POSITION}, skipping bid")

    # POST ASK (sell order) — unless we're already too short
    if current_position > -MAX_POSITION:
        try:
            current_ask_id = await client.sell(
                security_id=SECURITY_ID,
                price=ask_price,
                quantity=QUANTITY
            )
            print(f"Posted ask at {ask_price} for {QUANTITY} units")
        except Exception as e:
            if hasattr(e, 'wait_ms'):
                print(f"Rate limited, waiting {e.wait_ms}ms")
                await asyncio.sleep(e.wait_ms / 1000)
            else:
                print(f"Ask failed: {getattr(e, 'message', str(e))}")
    else:
        print(f"Position {current_position} <= -{MAX_POSITION}, skipping ask")


# ============================================================
# RUN — always at the bottom, starts everything
# ============================================================

client.run()
