import os
from dotenv import load_dotenv
from flask import Flask, render_template, redirect, url_for, request, flash, session
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, logout_user, current_user, login_required
from flask_bcrypt import Bcrypt
from functools import wraps
from datetime import datetime
from flask_socketio import SocketIO, join_room, emit

# ------------------ App Setup ------------------
app = Flask(__name__)
# Load environment variables from .env if present
load_dotenv()
app.config['SECRET_KEY'] = os.environ.get('SWIFTSERVE_SECRET', 'swiftserve_secret_key')
# Database configuration: prefer PostgreSQL if DATABASE_URL is provided,
# otherwise fall back to the bundled SQLite database.
basedir = os.path.abspath(os.path.dirname(__file__))
instance_dir = os.path.join(basedir, 'instance')
os.makedirs(instance_dir, exist_ok=True)

database_url = os.environ.get('DATABASE_URL')
if database_url:
    app.config['SQLALCHEMY_DATABASE_URI'] = database_url
else:
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + os.path.join(instance_dir, 'swiftserve.db')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db = SQLAlchemy(app)
bcrypt = Bcrypt(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message_category = 'info'

# Use threading mode to avoid Eventlet/Gevent issues on Windows
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

# ------------------ Models ------------------
class User(db.Model, UserMixin):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(128), nullable=False)
    role = db.Column(db.String(20), nullable=False)  # 'customer' or 'restaurant'
    restaurant = db.relationship('Restaurant', back_populates='user', uselist=False)
    orders = db.relationship('Order', back_populates='customer', lazy=True)

    def set_password(self, password):
        self.password_hash = bcrypt.generate_password_hash(password).decode('utf-8')

    def check_password(self, password):
        return bcrypt.check_password_hash(self.password_hash, password)

class Restaurant(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), unique=True, nullable=False)
    name = db.Column(db.String(100), nullable=False)
    address = db.Column(db.String(200), nullable=False)
    cuisines = db.Column(db.String(300), nullable=False)

    user = db.relationship('User', back_populates='restaurant')
    menu_items = db.relationship('MenuItem', back_populates='restaurant', lazy=True, cascade="all, delete-orphan")
    orders = db.relationship('Order', back_populates='restaurant', lazy=True)

    def get_cuisine_list(self):
        return [c.strip() for c in (self.cuisines or "").split(",") if c.strip()]

class MenuItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    restaurant_id = db.Column(db.Integer, db.ForeignKey('restaurant.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text)
    price = db.Column(db.Float, nullable=False)
    restaurant = db.relationship('Restaurant', back_populates='menu_items')

class Order(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    restaurant_id = db.Column(db.Integer, db.ForeignKey('restaurant.id'), nullable=False)
    customer_name = db.Column(db.String(100), nullable=False)
    customer_address = db.Column(db.String(200), nullable=False)
    customer_phone = db.Column(db.String(20), nullable=False)
    status = db.Column(db.String(50), default='Pending')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    customer = db.relationship('User', back_populates='orders')
    restaurant = db.relationship('Restaurant', back_populates='orders')
    items = db.relationship('OrderItem', back_populates='order', lazy=True, cascade="all, delete-orphan")

    @property
    def total_price(self):
        return sum(item.price_per_item * item.quantity for item in self.items)

class OrderItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('order.id'), nullable=False)
    menu_item_id = db.Column(db.Integer, db.ForeignKey('menu_item.id'), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    price_per_item = db.Column(db.Float, nullable=False)
    order = db.relationship('Order', back_populates='items')
    menu_item = db.relationship('MenuItem')

# ------------------ Login Manager ------------------
@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# ------------------ Decorators ------------------
def restaurant_required(f):
    @wraps(f)
    @login_required
    def decorated(*args, **kwargs):
        if current_user.role != 'restaurant':
            flash('Access denied.', 'danger')
            return redirect(url_for('home'))
        return f(*args, **kwargs)
    return decorated

# ------------------ Routes ------------------
@app.route('/')
@app.route('/home')
def home():
    restaurants = Restaurant.query.all()
    all_cuisines = ['Indian', 'Chinese', 'Italian', 'Mexican', 'American', 'Greek', 'Japanese']
    selected = [s.strip() for s in request.args.getlist('cuisine') if s.strip()]
    if selected:
        restaurants = [r for r in restaurants if any(s.lower() in [c.lower() for c in r.get_cuisine_list()] for s in selected)]
    return render_template('home.html', restaurants=restaurants, all_cuisines=all_cuisines, selected=selected)

# ------------------ Restaurant Menu ------------------
@app.route('/restaurant/<int:restaurant_id>')
def restaurant_menu(restaurant_id):
    restaurant = Restaurant.query.get_or_404(restaurant_id)
    menu_items = MenuItem.query.filter_by(restaurant_id=restaurant.id).all()
    return render_template('restaurant_menu.html', restaurant=restaurant, menu_items=menu_items)

# ------------------ Cart Helpers ------------------
def _get_cart():
    return session.get('cart', {})

def _save_cart(cart):
    session['cart'] = cart

def _cart_restaurant_id(cart):
    # Return the restaurant_id of items in cart or None
    if not cart:
        return None
    # Look up first item to get restaurant association
    first_item_id = next(iter(cart.keys()))
    item = MenuItem.query.get(int(first_item_id))
    return item.restaurant_id if item else None

# ------------------ Cart Routes ------------------
@app.post('/cart/add/<int:item_id>')
@login_required
def add_to_cart(item_id):
    if current_user.role != 'customer':
        flash('Only customers can add items to cart.', 'warning')
        return redirect(request.referrer or url_for('home'))

    item = MenuItem.query.get_or_404(item_id)
    quantity = max(1, int(request.form.get('quantity', 1)))
    cart = _get_cart()

    # Enforce single-restaurant cart
    cart_rest_id = _cart_restaurant_id(cart)
    if cart_rest_id is not None and cart_rest_id != item.restaurant_id:
        flash('Your cart contains items from another restaurant. Please checkout or clear cart first.', 'warning')
        return redirect(request.referrer or url_for('restaurant_menu', restaurant_id=item.restaurant_id))

    cart[str(item_id)] = cart.get(str(item_id), 0) + quantity
    _save_cart(cart)
    flash(f'Added {quantity} × {item.name} to cart.', 'success')
    return redirect(request.referrer or url_for('restaurant_menu', restaurant_id=item.restaurant_id))

@app.post('/cart/remove/<int:item_id>')
@login_required
def remove_from_cart(item_id):
    if current_user.role != 'customer':
        flash('Only customers can modify cart.', 'warning')
        return redirect(url_for('home'))
    cart = _get_cart()
    if str(item_id) in cart:
        del cart[str(item_id)]
        _save_cart(cart)
        flash('Item removed from cart.', 'info')
    return redirect(request.referrer or url_for('customer_dashboard'))

# ------------------ Customer Dashboard ------------------
@app.route('/customer/dashboard')
@login_required
def customer_dashboard():
    if current_user.role != 'customer':
        flash('Access denied.', 'danger')
        return redirect(url_for('home'))

    cart = _get_cart()
    cart_items = []
    total_price = 0.0
    for item_id, qty in cart.items():
        mi = MenuItem.query.get(int(item_id))
        if not mi:
            continue
        cart_items.append(type('CartItem', (), {
            'id': mi.id,
            'name': mi.name,
            'price': mi.price,
            'quantity': qty,
        }))
        total_price += mi.price * qty

    orders = Order.query.filter_by(customer_id=current_user.id).order_by(Order.created_at.desc()).all()
    return render_template('customer_dashboard.html', cart_items=cart_items, total_price=total_price, orders=orders)

# ------------------ Checkout ------------------
@app.route('/checkout', methods=['GET', 'POST'])
@login_required
def checkout():
    if current_user.role != 'customer':
        flash('Access denied.', 'danger')
        return redirect(url_for('home'))

    cart = _get_cart()
    cart_items = []
    total_price = 0.0
    for item_id, qty in cart.items():
        mi = MenuItem.query.get(int(item_id))
        if not mi:
            continue
        cart_items.append(type('CartItem', (), {
            'id': mi.id,
            'name': mi.name,
            'price': mi.price,
            'quantity': qty,
        }))
        total_price += mi.price * qty

    if request.method == 'POST' and cart_items:
        name = request.form.get('name', '').strip() or current_user.email
        address = request.form.get('address', '').strip()
        phone = request.form.get('phone', '').strip()
        if not address or not phone:
            flash('Please provide address and phone.', 'warning')
            return redirect(url_for('checkout'))

        # Associate order with the restaurant of the first item
        first_item = MenuItem.query.get(cart_items[0].id)
        order = Order(
            customer_id=current_user.id,
            restaurant_id=first_item.restaurant_id,
            customer_name=name,
            customer_address=address,
            customer_phone=phone,
            status='Preparing'
        )
        db.session.add(order)
        db.session.flush()  # get order.id before adding items

        for ci in cart_items:
            db.session.add(OrderItem(
                order_id=order.id,
                menu_item_id=ci.id,
                quantity=ci.quantity,
                price_per_item=ci.price
            ))

        db.session.commit()
        # Clear cart
        session.pop('cart', None)
        flash('Order placed! You can track it in your dashboard.', 'success')
        return redirect(url_for('customer_dashboard'))

    return render_template('checkout.html', cart_items=cart_items, total_price=total_price)

# ------------------ Restaurant Dashboard ------------------
@app.route('/dashboard')
@login_required
def dashboard():
    if current_user.role != 'restaurant':
        flash('Access denied.', 'danger')
        return redirect(url_for('home'))
    # Show recent orders for the restaurant
    rest = current_user.restaurant
    if not rest:
        flash('Create your restaurant profile first.', 'info')
        return redirect(url_for('home'))
    orders = Order.query.filter_by(restaurant_id=rest.id).order_by(Order.created_at.desc()).all()
    return render_template('restaurant_orders.html', orders=orders)

# Update order status (restaurant)
@app.post('/orders/<int:order_id>/status')
@login_required
def update_order_status(order_id):
    if current_user.role != 'restaurant':
        flash('Access denied.', 'danger')
        return redirect(url_for('home'))
    order = Order.query.get_or_404(order_id)
    if order.restaurant.user_id != current_user.id:
        flash('You cannot modify this order.', 'danger')
        return redirect(url_for('dashboard'))
    status = request.form.get('status', '').strip()
    if status not in ['Preparing', 'Ready for Pickup', 'Rejected', 'Out for Delivery', 'Delivered']:
        flash('Invalid status.', 'warning')
        return redirect(url_for('dashboard'))
    order.status = status
    db.session.commit()
    flash(f'Order #{order.id} status updated to {status}.', 'success')
    return redirect(url_for('dashboard'))

# ------------------ Menu Management (Restaurant Owner) ------------------
@app.route('/menu/add', methods=['GET', 'POST'])
@login_required
def add_menu_item():
    if current_user.role != 'restaurant' or not current_user.restaurant:
        flash('Access denied.', 'danger')
        return redirect(url_for('home'))
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        description = request.form.get('description', '').strip()
        try:
            price = float(request.form.get('price', '0'))
        except ValueError:
            price = 0
        if not name or price <= 0:
            flash('Please provide a valid name and price.', 'warning')
            return redirect(url_for('add_menu_item'))
        mi = MenuItem(
            restaurant_id=current_user.restaurant.id,
            name=name,
            description=description,
            price=price
        )
        db.session.add(mi)
        db.session.commit()
        flash('Menu item added.', 'success')
        return redirect(url_for('restaurant_menu', restaurant_id=current_user.restaurant.id))
    return render_template('add_menu_item.html')

@app.route('/menu/<int:item_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_menu_item(item_id):
    item = MenuItem.query.get_or_404(item_id)
    if current_user.role != 'restaurant' or item.restaurant.user_id != current_user.id:
        flash('Access denied.', 'danger')
        return redirect(url_for('home'))
    if request.method == 'POST':
        item.name = request.form.get('name', '').strip() or item.name
        item.description = request.form.get('description', '').strip()
        try:
            item.price = float(request.form.get('price', item.price))
        except ValueError:
            pass
        db.session.commit()
        flash('Menu item updated.', 'success')
        return redirect(url_for('restaurant_menu', restaurant_id=item.restaurant_id))
    return render_template('edit_menu_item.html', item=item)

@app.post('/menu/<int:item_id>/delete')
@login_required
def delete_menu_item(item_id):
    item = MenuItem.query.get_or_404(item_id)
    if current_user.role != 'restaurant' or item.restaurant.user_id != current_user.id:
        flash('Access denied.', 'danger')
        return redirect(url_for('home'))
    db.session.delete(item)
    db.session.commit()
    flash('Menu item deleted.', 'info')
    return redirect(url_for('restaurant_menu', restaurant_id=item.restaurant_id))
# ------------------ Order Details ------------------
@app.route('/orders/<int:order_id>')
@login_required
def order_details(order_id):
    order = Order.query.get_or_404(order_id)
    if current_user.role == 'customer' and order.customer_id != current_user.id:
        flash('Access denied to this order.', 'danger')
        return redirect(url_for('home'))
    if current_user.role == 'restaurant' and order.restaurant.user_id != current_user.id:
        flash('Access denied to this order.', 'danger')
        return redirect(url_for('home'))
    return render_template('order_details.html', order=order)

# ------------------ Delivery Agent ------------------
@app.route('/agent/dashboard')
@login_required
def agent_dashboard():
    if current_user.role != 'agent':
        flash('Access denied.', 'danger')
        return redirect(url_for('home'))
    # Show orders ready for pickup
    ready_orders = Order.query.filter(Order.status.in_(['Ready for Pickup', 'Preparing'])).order_by(Order.created_at.desc()).all()
    return render_template('agent_dashboard.html', ready_orders=ready_orders)

@app.post('/agent/accept/<int:order_id>')
@login_required
def agent_accept(order_id):
    if current_user.role != 'agent':
        flash('Access denied.', 'danger')
        return redirect(url_for('home'))
    order = Order.query.get_or_404(order_id)
    order.status = 'Out for Delivery'
    db.session.commit()
    flash(f'Order #{order.id} accepted for delivery.', 'success')
    return redirect(url_for('agent_dashboard'))

# ------------------ Authentication ------------------
@app.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('home'))
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        role = request.form.get('role', '')
        if not email or not password or role not in ('customer', 'restaurant', 'agent'):
            flash('Fill all fields correctly.', 'warning')
            return redirect(url_for('register'))
        if User.query.filter_by(email=email).first():
            flash('Email exists.', 'warning')
            return redirect(url_for('login'))
        user = User(email=email, role=role)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        flash('Registered! Please login.', 'success')
        return redirect(url_for('login'))
    return render_template('register.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('home'))
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        user = User.query.filter_by(email=email).first()
        if user and user.check_password(password):
            login_user(user, remember=True)
            flash(f'Welcome {user.email}!', 'success')
            if user.role == 'restaurant':
                return redirect(url_for('dashboard'))
            elif user.role == 'customer':
                return redirect(url_for('customer_dashboard'))
            else:
                return redirect(url_for('agent_dashboard'))
        flash('Invalid email or password.', 'danger')
    return render_template('login.html')

@app.route('/logout')
@login_required
def logout():
    logout_user()
    flash('Logged out.', 'info')
    return redirect(url_for('home'))

# ------------------ SocketIO Events ------------------
@socketio.on('join_order_room')
def handle_join_order(data):
    order_id = data if isinstance(data, int) else data.get('order_id')
    join_room(f'order_{order_id}')

# ------------------ Run App ------------------
if __name__ == '__main__':
    with app.app_context():
        db.create_all()
    # Use a new port and threading mode for Windows
    socketio.run(app, debug=True, host='127.0.0.1', port=5002, use_reloader=False, allow_unsafe_werkzeug=True)
