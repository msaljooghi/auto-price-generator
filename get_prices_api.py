import requests
import json

def get_items_data_and_save(data):
    try:
        with open("items_data.json", "w", encoding="utf-8") as json_file:
            json.dump(data, json_file, ensure_ascii=False, indent=4)
            
        print("اطلاعات با موفقیت در فایل items_data.json ذخیره شد!")
            
    except requests.exceptions.RequestException as e:
        print(f"خطا در برقراری ارتباط با سرور: {e}")
    except IOError as e:
        print(f"خطا در ذخیره فایل جیسون: {e}")


def get_items_prices():
    url = "https://api.hesabfa.com/v1/item/getItems" 
    
    payload = {
        "apiKey": "KmhgSTsfO6X2vKAwCy9YH6YJiLvko02k",
        "loginToken": "79bffeaa566d220cd05db42466adfdcf3d3a72b6c98c9e302b3a1d3405a0f963dc68dcfe4ed5eb50c645ec7f30f31ed4",
        "userId": "",
        "password": "",
        "queryInfo": {
            "sortBy": 'Code',
            "sortDesc": "true",
            "take": "1000",
		    "skip": "0"            

        }
    }

    try:
        response = requests.post(url, json=payload)
        response.raise_for_status()
        
        # تبدیل پاسخ سرور از JSON به دیکشنری پایتون
        data = response.json()
        
        # بررسی وضعیت پاسخ خود حسابفا (معمولا یک فیلد مثل Success یا ErrorCode دارند)
        if data.get("Success"):

            get_items_data_and_save(data)
            
        else:
            print(f"خطا از سمت حسابفا: {data.get('ErrorMessage')}")
            
    except requests.exceptions.RequestException as e:
        print(f"خطا در برقراری ارتباط با سرور: {e}")

# اجرای تابع
if __name__ == "__main__":
    get_items_prices()
