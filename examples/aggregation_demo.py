"""Demonstration of Jumonji's aggregation pipeline features.

This script shows how to use MongoDB's aggregation framework with examples that
are easy to understand.
"""

from jumonji import JumonjiClient
from datetime import datetime, timezone
import random


def setup_sample_data(client):
    """Create sample data for demonstrations."""
    # Sample e-commerce data
    orders = client.demo.orders
    orders.drop()
    
    sample_orders = [
        {"_id": 1, "customer": "Alice", "category": "Electronics", "product": "Laptop", "price": 1200, "quantity": 1, "date": datetime(2024, 1, 15)},
        {"_id": 2, "customer": "Bob", "category": "Electronics", "product": "Mouse", "price": 25, "quantity": 2, "date": datetime(2024, 1, 16)},
        {"_id": 3, "customer": "Alice", "category": "Books", "product": "Python Guide", "price": 45, "quantity": 1, "date": datetime(2024, 1, 17)},
        {"_id": 4, "customer": "Charlie", "category": "Electronics", "product": "Keyboard", "price": 75, "quantity": 1, "date": datetime(2024, 1, 18)},
        {"_id": 5, "customer": "Bob", "category": "Books", "product": "Data Science", "price": 60, "quantity": 2, "date": datetime(2024, 1, 19)},
        {"_id": 6, "customer": "Alice", "category": "Electronics", "product": "Monitor", "price": 300, "quantity": 1, "date": datetime(2024, 1, 20)},
        {"_id": 7, "customer": "Charlie", "category": "Books", "product": "AI Basics", "price": 50, "quantity": 1, "date": datetime(2024, 1, 21)},
        {"_id": 8, "customer": "Bob", "category": "Electronics", "product": "Webcam", "price": 80, "quantity": 1, "date": datetime(2024, 1, 22)},
    ]
    orders.insert_many(sample_orders)
    
    # Sample employee data for joins
    employees = client.demo.employees
    employees.drop()
    
    sample_employees = [
        {"_id": 101, "name": "Alice", "department": "Engineering", "salary": 95000, "manager_id": 103},
        {"_id": 102, "name": "Bob", "department": "Sales", "salary": 65000, "manager_id": 104},
        {"_id": 103, "name": "Charlie", "department": "Engineering", "salary": 120000, "manager_id": None},
        {"_id": 104, "name": "Diana", "department": "Sales", "salary": 100000, "manager_id": None},
        {"_id": 105, "name": "Eve", "department": "Engineering", "salary": 85000, "manager_id": 103},
        {"_id": 106, "name": "Frank", "department": "Sales", "salary": 70000, "manager_id": 104},
    ]
    employees.insert_many(sample_employees)
    
    # Sample time-series data for window functions
    stock_prices = client.demo.stock_prices
    stock_prices.drop()
    
    sample_prices = [
        {"_id": 1, "symbol": "TECH", "price": 100, "date": datetime(2024, 1, 1)},
        {"_id": 2, "symbol": "TECH", "price": 105, "date": datetime(2024, 1, 2)},
        {"_id": 3, "symbol": "TECH", "price": 103, "date": datetime(2024, 1, 3)},
        {"_id": 4, "symbol": "TECH", "price": 108, "date": datetime(2024, 1, 4)},
        {"_id": 5, "symbol": "TECH", "price": 110, "date": datetime(2024, 1, 5)},
        {"_id": 6, "symbol": "RETAIL", "price": 50, "date": datetime(2024, 1, 1)},
        {"_id": 7, "symbol": "RETAIL", "price": 52, "date": datetime(2024, 1, 2)},
        {"_id": 8, "symbol": "RETAIL", "price": 51, "date": datetime(2024, 1, 3)},
        {"_id": 9, "symbol": "RETAIL", "price": 53, "date": datetime(2024, 1, 4)},
        {"_id": 10, "symbol": "RETAIL", "price": 54, "date": datetime(2024, 1, 5)},
    ]
    stock_prices.insert_many(sample_prices)
    
    print("✓ Sample data created")


def demo_basic_aggregation():
    """DEMO 1: Basic aggregation with $match, $group, $sort"""
    print("\n" + "=" * 70)
    print("DEMO 1: Basic Aggregation - Total Sales by Category")
    print("=" * 70)
    
    client = JumonjiClient()
    setup_sample_data(client)
    
    # Calculate total sales by category
    pipeline = [
        # Calculate total for each order
        {"$project": {
            "category": 1,
            "total": {"$multiply": ["$price", "$quantity"]}
        }},
        # Group by category and sum totals
        {"$group": {
            "_id": "$category",
            "total_sales": {"$sum": "$total"},
            "num_orders": {"$sum": 1}
        }},
        # Sort by total_sales descending
        {"$sort": {"total_sales": -1}}
    ]
    
    print("\nPipeline:")
    for i, stage in enumerate(pipeline, 1):
        print(f"  {i}. {list(stage.keys())[0]}")
    
    results = list(client.demo.orders.aggregate(pipeline))
    
    print("\nResults:")
    for doc in results:
        print(f"  {doc['_id']}: ${doc['total_sales']} ({doc['num_orders']} orders)")


def demo_customer_analysis():
    """DEMO 2: Customer spending analysis"""
    print("\n" + "=" * 70)
    print("DEMO 2: Customer Analysis - Who Spends the Most?")
    print("=" * 70)
    
    client = JumonjiClient()
    setup_sample_data(client)  # Need to setup data first
    orders = client.demo.orders
    
    pipeline = [
        # Calculate order total
        {"$project": {
            "customer": 1,
            "order_total": {"$multiply": ["$price", "$quantity"]}
        }},
        # Group by customer
        {"$group": {
            "_id": "$customer",
            "total_spent": {"$sum": "$order_total"},
            "num_orders": {"$sum": 1},
            "avg_order_value": {"$avg": "$order_total"}
        }},
        # Sort by total spent
        {"$sort": {"total_spent": -1}},
        # Rename _id to customer
        {"$project": {
            "customer": "$_id",
            "total_spent": 1,
            "num_orders": 1,
            "avg_order_value": 1,
            "_id": 0
        }}
    ]
    
    results = list(orders.aggregate(pipeline))
    
    print("\nTop Customers:")
    for doc in results:
        print(f"  {doc['customer']}: ${doc['total_spent']:.2f} " +
              f"({doc['num_orders']} orders, avg ${doc['avg_order_value']:.2f})")


def demo_unwind():
    """DEMO 3: $unwind - Working with arrays"""
    print("\n" + "=" * 70)
    print("DEMO 3: $unwind - Expanding Array Fields")
    print("=" * 70)
    
    client = JumonjiClient()
    
    # Create data with arrays
    products = client.demo.products
    products.drop()
    products.insert_many([
        {"_id": 1, "name": "Laptop", "tags": ["electronics", "computers", "portable"]},
        {"_id": 2, "name": "Book", "tags": ["education", "reading"]},
        {"_id": 3, "name": "Phone", "tags": ["electronics", "mobile", "communication"]},
    ])
    
    # Count how many products have each tag
    pipeline = [
        {"$unwind": "$tags"},
        {"$group": {
            "_id": "$tags",
            "count": {"$sum": 1},
            "products": {"$push": "$name"}
        }},
        {"$sort": {"count": -1}}
    ]
    
    results = list(products.aggregate(pipeline))
    
    print("\nTag Statistics:")
    for doc in results:
        print(f"  {doc['_id']}: {doc['count']} products ({', '.join(doc['products'])})")


def demo_lookup():
    """DEMO 4: $lookup - Joining collections"""
    print("\n" + "=" * 70)
    print("DEMO 4: $lookup - Joining Employee and Manager Data")
    print("=" * 70)
    
    client = JumonjiClient()
    setup_sample_data(client)
    employees = client.demo.employees
    
    # Join employees with their managers
    pipeline = [
        {"$match": {"manager_id": {"$ne": None}}},
        {"$lookup": {
            "from": "employees",
            "localField": "manager_id",
            "foreignField": "_id",
            "as": "manager_info"
        }},
        {"$unwind": "$manager_info"},
        {"$project": {
            "name": 1,
            "department": 1,
            "salary": 1,
            "manager_name": "$manager_info.name",
            "_id": 0
        }},
        {"$sort": {"name": 1}}
    ]
    
    results = list(employees.aggregate(pipeline))
    
    print("\nEmployee-Manager Relationships:")
    for doc in results:
        print(f"  {doc['name']} ({doc['department']}) reports to {doc['manager_name']}")


def demo_graph_lookup():
    """DEMO 5: $graphLookup - Recursive hierarchy traversal"""
    print("\n" + "=" * 70)
    print("DEMO 5: $graphLookup - Finding All Reports (Direct + Indirect)")
    print("=" * 70)
    
    client = JumonjiClient()
    setup_sample_data(client)
    employees = client.demo.employees
    
    # Find all direct and indirect reports for Charlie (manager)
    pipeline = [
        {"$match": {"name": "Charlie"}},
        {"$graphLookup": {
            "from": "employees",
            "startWith": "$_id",
            "connectFromField": "_id",
            "connectToField": "manager_id",
            "as": "all_reports",
            "depthField": "reporting_level"
        }}
    ]
    
    results = list(employees.aggregate(pipeline))
    
    print("\nOrganizational Hierarchy:")
    for doc in results:
        print(f"\n  {doc['name']} ({doc['department']}) has {len(doc.get('all_reports', []))} total reports:")
        for report in sorted(doc.get('all_reports', []), key=lambda x: x.get('reporting_level', 0)):
            indent = "    " * (report.get('reporting_level', 0) + 1)
            print(f"{indent}└─ {report['name']} (Level {report.get('reporting_level', 0)})")


def demo_window_functions():
    """DEMO 6: $setWindowFields - Moving averages and rankings"""
    print("\n" + "=" * 70)
    print("DEMO 6: $setWindowFields - 3-Day Moving Average for Stocks")
    print("=" * 70)
    
    client = JumonjiClient()
    setup_sample_data(client)
    stock_prices = client.demo.stock_prices
    
    # Calculate 3-day moving average
    pipeline = [
        {"$setWindowFields": {
            "partitionBy": "$symbol",
            "sortBy": {"date": 1},
            "output": {
                "moving_avg_3day": {
                    "$avg": "$price",
                    "window": {
                        "documents": [-2, 0]  # Current + 2 previous days
                    }
                },
                "day_number": {
                    "$documentNumber": {}
                }
            }
        }},
        {"$project": {
            "symbol": 1,
            "date": 1,
            "price": 1,
            "moving_avg_3day": 1,
            "day_number": 1,
            "_id": 0
        }},
        {"$sort": {"symbol": 1, "date": 1}}
    ]
    
    results = list(stock_prices.aggregate(pipeline))
    
    print("\nStock Price Analysis:")
    current_symbol = None
    for doc in results:
        if doc['symbol'] != current_symbol:
            current_symbol = doc['symbol']
            print(f"\n  {current_symbol}:")
        
        print(f"    Day {doc['day_number']}: ${doc['price']} " +
              f"(3-day avg: ${doc.get('moving_avg_3day', 'N/A'):.2f})" if doc.get('moving_avg_3day') else f"    Day {doc['day_number']}: ${doc['price']} (3-day avg: N/A)")


def demo_complex_pipeline():
    """DEMO 7: Complex multi-stage pipeline"""
    print("\n" + "=" * 70)
    print("DEMO 7: Complex Pipeline - Department Salary Analysis")
    print("=" * 70)
    
    client = JumonjiClient()
    setup_sample_data(client)
    employees = client.demo.employees
    
    pipeline = [
        # Group by department
        {"$group": {
            "_id": "$department",
            "avg_salary": {"$avg": "$salary"},
            "min_salary": {"$min": "$salary"},
            "max_salary": {"$max": "$salary"},
            "num_employees": {"$sum": 1},
            "employees": {"$push": "$name"}
        }},
        # Calculate salary range
        {"$project": {
            "department": "$_id",
            "avg_salary": 1,
            "min_salary": 1,
            "max_salary": 1,
            "salary_range": {"$subtract": ["$max_salary", "$min_salary"]},
            "num_employees": 1,
            "employees": 1,
            "_id": 0
        }},
        # Sort by average salary
        {"$sort": {"avg_salary": -1}}
    ]
    
    results = list(employees.aggregate(pipeline))
    
    print("\nDepartment Salary Statistics:")
    for doc in results:
        print(f"\n  {doc['department']}:")
        print(f"    Employees: {doc['num_employees']} ({', '.join(doc['employees'])})")
        print(f"    Avg Salary: ${doc['avg_salary']:,}")
        print(f"    Range: ${doc['min_salary']:,} - ${doc['max_salary']:,} " +
              f"(spread: ${doc['salary_range']:,})")


def main():
    """Run all demonstrations."""
    print("\n" + "=" * 70)
    print("Jumonji Aggregation Pipeline Demonstrations")
    print("=" * 70)
    
    demo_basic_aggregation()
    demo_customer_analysis()
    demo_unwind()
    demo_lookup()
    demo_graph_lookup()
    demo_window_functions()
    demo_complex_pipeline()
    
    print("\n" + "=" * 70)
    print("Summary")
    print("=" * 70)
    print("""
Aggregation Pipeline Stages Demonstrated:

1. $match      - Filter documents (like find() but in pipeline)
2. $project    - Reshape documents, compute new fields
3. $group      - Group documents and calculate aggregates
4. $sort       - Sort documents
5. $limit      - Limit number of documents
6. $skip       - Skip documents
7. $unwind     - Expand array fields into separate documents
8. $lookup     - Join with another collection (like SQL JOIN)
9. $graphLookup - Recursive graph traversal (hierarchies, networks)
10. $setWindowFields - Window functions (moving averages, rankings)

Common Accumulators in $group:
- $sum    - Sum values or count documents
- $avg    - Average of values
- $min    - Minimum value
- $max    - Maximum value
- $push   - Collect all values into array
- $addToSet - Collect unique values into array
- $first  - First value in group
- $last   - Last value in group

Window Functions in $setWindowFields:
- $avg    - Moving average over window
- $sum    - Rolling sum over window
- $min/$max - Min/max in window
- $rank   - Rank within partition
- $documentNumber - Sequential number within partition

Use Cases:
✓ Analytics and reporting
✓ Data transformation and ETL
✓ Complex filtering and aggregation
✓ Joining related data
✓ Time-series analysis
✓ Hierarchical data traversal
✓ Statistical calculations
""")


if __name__ == "__main__":
    main()
