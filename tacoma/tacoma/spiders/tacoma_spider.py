import scrapy
from scrapy.cmdline import execute
import json
import os
import gzip


class TacomaSpiderSpider(scrapy.Spider):
    name = "tacoma_spider"
    allowed_domains = ["www.tacomascrew.com"]
    start_urls = ["https://www.tacomascrew.com/all-categories"]

    cookies = {
        'CurrentLanguageId': 'a26095ef-c714-e311-ba31-d43d7e4e88b2',
        'SetContextLanguageCode': 'en-us',
        'CurrentCurrencyId': '30b432b9-a104-e511-96f5-ac9e17867f77',
    }

    headers = {
        'accept': 'application/json, text/plain, */*',
        'user-agent': 'Mozilla/5.0',
        'x-requested-with': 'XMLHttpRequest',
        'content-type': 'application/json',
    }

    custom_settings = {
        "FEEDS": {
            "product_Details.json": {
                "format": "json",
                "encoding": "utf8",
                "indent": 4,
                "overwrite": True
            }
        }
    }

    def __init__(self, *args, **kwargs):
        super(TacomaSpiderSpider, self).__init__(*args, **kwargs)
        self.visited = set()

        # Optional folders for raw API response backup
        self.inventory_folder = os.path.join(os.getcwd(), "inventory_pages")
        self.price_folder = os.path.join(os.getcwd(), "price_pages")
        os.makedirs(self.inventory_folder, exist_ok=True)
        os.makedirs(self.price_folder, exist_ok=True)

    def parse(self, response):
        categories = response.xpath("//div[contains(@class,'category-card')]//a/@href").getall()

        for category in categories:
            if category and category not in self.visited:
                self.visited.add(category)

                url = f"https://www.tacomascrew.com/api/v1/catalogpages?path={category}"

                yield scrapy.Request(
                    url=url,
                    headers=self.headers,
                    cookies=self.cookies,
                    callback=self.categories
                )

    def categories(self, response):
        data = response.json()
        main_category = data.get("category", {})
        sub_categories = main_category.get("subCategories")

        if sub_categories:
            for sub in sub_categories:
                path = sub.get("path")

                if path and path not in self.visited:
                    self.visited.add(path)
                    url = f"https://www.tacomascrew.com/api/v1/catalogpages?path={path}"
                    yield scrapy.Request(
                        url=url,
                        headers=self.headers,
                        cookies=self.cookies,
                        callback=self.categories
                    )
        else:
            category_id = main_category.get("id")

            if category_id:
                url = f"https://www.tacomascrew.com/api/v1/products?categoryId={category_id}&page=1&pageSize=50"

                yield scrapy.Request(
                    url=url,
                    headers=self.headers,
                    cookies=self.cookies,
                    callback=self.parse_all_products
                )

    def parse_all_products(self, response):
        data = response.json()
        products = data.get("products", [])

        for product in products:
            product_id = product.get("id")
            if not product_id:
                continue

            api_url = (
                f"https://www.tacomascrew.com/api/v1/products/{product_id}"
                f"?addToRecentlyViewed=true"
                f"&applyPersonalization=true"
                f"&expand=documents,specifications,styledproducts,htmlcontent,attributes,crosssells,pricing,relatedproducts,brand"
                f"&includeAlternateInventory=true"
                f"&includeAttributes=IncludeOnProduct,NotFromCategory"
            )

            yield scrapy.Request(
                url=api_url,
                headers=self.headers,
                cookies=self.cookies,
                callback=self.parse_product_detail,
                meta={
                    "product_url": product.get("productDetailUrl"),
                    "product_name": product.get("name"),
                    "product_id": product_id
                }
            )

        next_url = data.get("pagination", {}).get("nextPageUri")
        if next_url:
            if not next_url.startswith("http"):
                next_url = f"https://www.tacomascrew.com{next_url}"

            yield scrapy.Request(
                url=next_url,
                headers=self.headers,
                cookies=self.cookies,
                callback=self.parse_all_products
            )

    def parse_product_detail(self, response):
        data = response.json()
        product = data.get("product", {})

        product_id = product.get("id") or response.meta.get("product_id")

        product_url = response.meta.get("product_url")
        if product_url and not product_url.startswith("http"):
            product_url = f"https://www.tacomascrew.com{product_url}"

        item = {
            "product_id": product_id,
            "product_name": product.get("productTitle") or response.meta.get("product_name"),
            "product_url": product_url,
            "product_description": product.get("shortDescription"),
            "price": product.get("basicListPrice"),
            "shipping_weight": product.get("shippingWeight"),
            "product_image": product.get("smallImagePath"),
            "brand": (product.get("brand") or {}).get("name") if isinstance(product.get("brand"), dict) else product.get("brand"),
            "item_specifications": []
        }

        # Fix image URL if relative
        if item["product_image"] and not str(item["product_image"]).startswith("http"):
            item["product_image"] = f"https://www.tacomascrew.com{item['product_image']}"

        # Collect attribute/specification data
        for att in product.get("attributeTypes", []):
            key = att.get("label") or att.get("name")

            for val in att.get("attributeValues", []):
                value = val.get("valueDisplay") or val.get("value")
                if key and value:
                    item["item_specifications"].append({
                        "key": key,
                        "value": value
                    })

        if not product_id:
            yield item
            return

        yield scrapy.Request(
            url="https://www.tacomascrew.com/api/v1/realtimeinventory",
            method="POST",
            headers=self.headers,
            cookies=self.cookies,
            body=json.dumps({"productIds": [product_id]}),
            callback=self.parse_stock,
            meta={"product_data": item, "prod_id": product_id}
        )

    def parse_stock(self, response):
        data = response.json()
        prod_id = response.meta["prod_id"]
        product_data = response.meta["product_data"]

        # Save inventory raw response as normal json
        inventory_file = os.path.join(self.inventory_folder, f"{prod_id}.json")
        with open(inventory_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)

        # Optional gzip backup
        inventory_gz_file = os.path.join(self.inventory_folder, f"{prod_id}.json.gz")
        with gzip.open(inventory_gz_file, "wt", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

        inventory_results = data.get("realTimeInventoryResults", [])
        if inventory_results:
            inventory_availability = inventory_results[0].get("inventoryAvailabilityDtos", [])
            if inventory_availability:
                availability_data = inventory_availability[0].get("availability", {})
                product_data["inStock"] = availability_data.get("message")
            else:
                product_data["inStock"] = None
        else:
            product_data["inStock"] = None

        yield scrapy.Request(
            url="https://www.tacomascrew.com/api/v1/realtimepricing",
            method="POST",
            headers=self.headers,
            cookies=self.cookies,
            body=json.dumps({
                "productPriceParameters": [
                    {
                        "productId": prod_id,
                        "unitOfMeasure": "EA",
                        "qtyOrdered": 1
                    }
                ]
            }),
            callback=self.parse_price,
            meta={"product_data": product_data, "prod_id": prod_id}
        )

    def parse_price(self, response):
        product_data = response.meta["product_data"]
        prod_id = response.meta["prod_id"]
        data = response.json()

        # Save price raw response as normal json
        price_file = os.path.join(self.price_folder, f"{prod_id}.json")
        with open(price_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)

        # Optional gzip backup
        price_gz_file = os.path.join(self.price_folder, f"{prod_id}.json.gz")
        with gzip.open(price_gz_file, "wt", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

        pricing_results = data.get("realTimePricingResults", [])
        if pricing_results:
            product_data["price"] = pricing_results[0].get("extendedActualPriceDisplay") or product_data.get("price")

        yield product_data


if __name__ == '__main__':
    execute("scrapy crawl tacoma_spider".split())