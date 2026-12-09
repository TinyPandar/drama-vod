FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY sql ./sql
EXPOSE 8088
# 不挂 volumes、不读仓库里的 .env：所有配置与密钥只从环境变量来
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8088"]
