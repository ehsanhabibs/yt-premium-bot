FROM python:3.12-slim
WORKDIR /app
COPY bot.py .
RUN python bot.py --self-test
CMD ["python", "-u", "bot.py"]
