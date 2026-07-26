import re
from datetime import datetime
from fastapi import FastAPI, Form, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy.orm import Session
from bs4 import BeautifulSoup

from database import get_db
from models import Hotel, Room, Booking, BookingStatus

app = FastAPI(title="Hotel PMS")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

def parse_booking_html(html_content: str):
    soup = BeautifulSoup(html_content, "html.parser")
    
    # Try finding elements by id first (easy case)
    guest_name_elem = soup.find(id="guest_name")
    check_in_elem = soup.find(id="check_in")
    check_out_elem = soup.find(id="check_out")
    total_price_elem = soup.find(id="total_price")
    
    # Fallback to extracting from tables if standard IDs are missing
    if not all([guest_name_elem, check_in_elem, check_out_elem, total_price_elem]):
        # Very simple fallback: find labels and get next sibling's text
        data = {}
        for row in soup.find_all("tr"):
            cells = row.find_all(["th", "td"])
            if len(cells) == 2:
                key = cells[0].get_text(strip=True).lower()
                val = cells[1].get_text(strip=True)
                if "guest name" in key:
                    data["guest_name"] = val
                elif "check-in" in key or "check in" in key:
                    data["check_in"] = val
                elif "check-out" in key or "check out" in key:
                    data["check_out"] = val
                elif "total price" in key:
                    data["total_price"] = val
        
        guest_name = data.get("guest_name", "")
        check_in_str = data.get("check_in", "")
        check_out_str = data.get("check_out", "")
        total_price_str = data.get("total_price", "")
    else:
        guest_name = guest_name_elem.get_text(strip=True)
        check_in_str = check_in_elem.get_text(strip=True)
        check_out_str = check_out_elem.get_text(strip=True)
        total_price_str = total_price_elem.get_text(strip=True)

    if not guest_name or not check_in_str or not check_out_str:
        raise ValueError("Missing required booking fields in email")

    # Clean price (e.g. $150.00 -> 150.0)
    price_match = re.search(r"[\d\.]+", total_price_str)
    total_price = float(price_match.group(0)) if price_match else 0.0
    
    # Parse dates (assume YYYY-MM-DD)
    try:
        check_in = datetime.strptime(check_in_str, "%Y-%m-%d")
        check_out = datetime.strptime(check_out_str, "%Y-%m-%d")
    except ValueError as e:
        raise ValueError(f"Date parsing failed: {e}")

    return {
        "guest_name": guest_name,
        "check_in": check_in,
        "check_out": check_out,
        "total_price": total_price
    }


@app.post("/v1/webhooks/booking-email")
async def process_booking_email(
    recipient: str = Form(...),
    body_html: str = Form(alias="body-html"),
    db: Session = Depends(get_db)
):
    # Extract hotel_id from recipient (e.g., hotel_123@inbound.ourpms.com)
    match = re.search(r"hotel_(\d+)@", recipient)
    if not match:
        raise HTTPException(status_code=400, detail="Invalid recipient format")
    hotel_id = int(match.group(1))

    # Verify hotel exists
    hotel = db.query(Hotel).filter(Hotel.id == hotel_id).first()
    if not hotel:
        raise HTTPException(status_code=404, detail="Hotel not found")

    # Parse HTML using BeautifulSoup
    try:
        booking_data = parse_booking_html(body_html)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Find an available room for the hotel
    room = db.query(Room).filter(Room.hotel_id == hotel_id, Room.status == "AVAILABLE").first()
    if not room:
        raise HTTPException(status_code=400, detail="No available rooms for this hotel to assign")

    # Create the booking
    booking = Booking(
        hotel_id=hotel_id,
        room_id=room.id,
        guest_name=booking_data["guest_name"],
        check_in=booking_data["check_in"],
        check_out=booking_data["check_out"],
        total_price=booking_data["total_price"],
        status=BookingStatus.CONFIRMED
    )
    db.add(booking)
    db.commit()
    db.refresh(booking)

    return {"status": "success", "booking_id": booking.id}

@app.get("/v1/bookings")
def get_bookings(hotel_id: int = 1, db: Session = Depends(get_db)):
    bookings = db.query(Booking).filter(Booking.hotel_id == hotel_id).all()
    result = []
    for b in bookings:
        result.append({
            "id": b.id,
            "guest_name": b.guest_name,
            "room_number": b.room.room_number if b.room else "N/A",
            "check_in": b.check_in,
            "check_out": b.check_out,
            "total_price": b.total_price,
            "status": b.status
        })
    return result

class WalkInBooking(BaseModel):
    hotel_id: int = 1
    guest_name: str
    room_id: int
    check_in: datetime
    check_out: datetime
    total_price: float

@app.post("/v1/bookings")
def create_booking(booking_in: WalkInBooking, db: Session = Depends(get_db)):
    booking = Booking(
        hotel_id=booking_in.hotel_id,
        room_id=booking_in.room_id,
        guest_name=booking_in.guest_name,
        check_in=booking_in.check_in,
        check_out=booking_in.check_out,
        total_price=booking_in.total_price,
        status=BookingStatus.CONFIRMED
    )
    db.add(booking)
    db.commit()
    db.refresh(booking)
    return {"status": "success", "booking_id": booking.id}

@app.get("/v1/rooms")
def get_rooms(hotel_id: int = 1, db: Session = Depends(get_db)):
    rooms = db.query(Room).filter(Room.hotel_id == hotel_id).all()
    return [{"id": r.id, "room_number": r.room_number, "status": r.status} for r in rooms]
