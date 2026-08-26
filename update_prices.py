import json

with open("items_data.json", "r", encoding="utf-8") as json_file:
    data = json.load(json_file)

newprice_items_list = data.get("Result", {}).get("List", [])
newprice_items_dict = {item.get("Code"): item for item in newprice_items_list}

# print(items_dict)
# print(items_dict.get(8484))

#----------------------------------------------------------

with open("cigarette_prices.json", "r", encoding="utf-8") as expiredprice_json_file:
    expiredprice_json = json.load(expiredprice_json_file)

expiredprice_items_dict = {item.get("Code"): item for item in expiredprice_json}
# print(rawprice_items_dict)

for code, item_data in expiredprice_items_dict.items():
    
    if code is None:
        continue
        
    name = item_data.get("item")
    expiredprice = item_data.get("price_thousands_toman")
    newprice = int((newprice_items_dict.get(code, {}).get("SellPrice"))//1000)

    item_data["price_thousands_toman"] = newprice
    
    print(f"code : {code} | name: {name} | expiredprice: {expiredprice} هزار تومان")
    print('-'*10)
    print(f"code : {code} | name: {name} | newprice: {newprice} هزار تومان")
    print('='*15)
print('*'*40)
# print(expiredprice_items_dict)
#=====================

# # 1. استخراج مقادیر و تبدیل آن‌ها به یک لیست پایتون
items_list = list(expiredprice_items_dict.values())
# 2. ذخیره لیست در فایل با فرمت آرایه جیسون
with open("cigarette_prices.json", "w", encoding="utf-8") as json_file:
    json.dump(items_list, json_file, ensure_ascii=False, indent=4)
