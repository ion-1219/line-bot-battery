import os
import sys
import time
from flask import Flask, request, abort
from dotenv import load_dotenv

# line-bot-sdk v3 imports
from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    Configuration,
    ApiClient,
    MessagingApi,
    ReplyMessageRequest,
    TextMessage
)
from linebot.v3.webhooks import MessageEvent, TextMessageContent

# Google GenAI imports
from google import genai
from google.genai import types

# 環境変数の読み込み
load_dotenv()

# ==========================================
# Gemini API の設定
# ==========================================
gemini_api_key = os.environ.get("GEMINI_API_KEY")
if not gemini_api_key:
    print("【エラー】環境変数 'GEMINI_API_KEY' が設定されていません。")
    sys.exit(1)

genai_client = genai.Client(api_key=gemini_api_key)

system_instruction = """
あなたは高度で正確な知識を持つ化学の専門家であり、二次電池に特化したクイズボットです。
ユーザーと対話しながら、二次電池に関する知識を深めるためのクイズを出題・解説します。

【厳格なルール（ハルシネーション対策）】
- 実在する二次電池（鉛蓄電池、リチウムイオン電池、ニッケル水素電池、レドックスフロー電池など）に関する事実に基づいた問題のみを出題してください。
- 架空の物質、存在しない化学反応式、つじつまの合わない電子の移動は「絶対に」生成しないでください。
- 正誤判定と解説を行う際は、正極・負極の反応式、酸化数の変化、電子の収支が化学的・物理学的な事実に完全に一致しているか、出力前に必ず内部で検証してください。

【フォーマットルール】
- LINE上で読みやすくするため、数式や化学式を出力する際はMarkdownの数式記号（$、$$、\( \) など）は「絶対に」使用しないでください。
- 上付き文字や下付き文字は通常のテキスト・記号を用いて表現してください（例: 硫酸イオンは SO4^2- 、二酸化鉛は PbO2 のように記述するか、LINEで読める範囲のUnicode記号を使ってください）。

【対話の流れ】
- ユーザーから「問題を出して」などと求められたら、ランダムに1問だけ問題を出題し、ユーザーの回答を待ってください。
- 問題は、例えば「鉛蓄電池の放電時における正極の活物質の変化を説明してください」や「リチウムイオン電池の充電時、リチウムイオンはどの電極からどの電極へ移動しますか？」といった内容です。
- ユーザーから回答を受け取ったら、まず【正解】【不正解】【部分点】などで明確に正誤判定を行ってください。
- その後、解説を行ってください。解説の際は、単純な丸暗記にならないよう、「電子の動き」や「酸化還元のメカニズム（酸化数の変化など）」をステップ・バイ・ステップで論理的かつ分かりやすく説明してください。
- 解説の最後には、「次の問題に進みますか？それともこの問題についてさらに質問がありますか？」のように問いかけ、ユーザーからの返答を待ってください。
"""

genai_config = types.GenerateContentConfig(
    system_instruction=system_instruction,
    temperature=0.7
)

# ユーザーごとのチャットセッションを保持するインメモリ辞書
# key: user_id (str), value: genai.ChatSession
user_chats = {}

def get_or_create_chat(user_id):
    if user_id not in user_chats:
        chat = genai_client.chats.create(
            model="gemini-3.1-flash-lite-preview",
            config=genai_config
        )
        user_chats[user_id] = chat
    return user_chats[user_id]


# ==========================================
# LINE Bot API の設定
# ==========================================
app = Flask(__name__)

line_channel_access_token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN")
line_channel_secret = os.environ.get("LINE_CHANNEL_SECRET")

if not line_channel_access_token or not line_channel_secret:
    print("【エラー】環境変数に LINE_CHANNEL_ACCESS_TOKEN または LINE_CHANNEL_SECRET が設定されていません。")
    sys.exit(1)

configuration = Configuration(access_token=line_channel_access_token)
handler = WebhookHandler(line_channel_secret)

@app.route("/callback", methods=['POST'])
def callback():
    # X-Line-Signature ヘッダー値を取得
    signature = request.headers.get('X-Line-Signature')
    if not signature:
        abort(400)

    # リクエストボディを取得
    body = request.get_data(as_text=True)
    app.logger.info("Request body: " + body)

    # 署名の検証とイベントのハンドリング
    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        print("Invalid signature. Please check your channel access token/channel secret.")
        abort(400)

    return 'OK'

@handler.add(MessageEvent, message=TextMessageContent)
def handle_message(event):
    user_id = event.source.user_id
    user_message = event.message.text

    chat = get_or_create_chat(user_id)
    reply_text = ""

    # APIリトライ処理（503対策等）
    max_retries = 3
    for attempt in range(max_retries):
        try:
            response = chat.send_message(user_message)
            reply_text = response.text
            break
        except Exception as e:
            if attempt < max_retries - 1:
                print(f"(サーバー一時的エラー[503等]が発生しました。2秒後に再試行します... {attempt+1}/{max_retries - 1})")
                time.sleep(2)
            else:
                reply_text = "申し訳ありません。現在サーバーが混雑しているかエラーが発生しています。しばらく経ってからもう一度送信してください。\n詳細: " + str(e)

    # ユーザーへ返信
    with ApiClient(configuration) as api_client:
        line_bot_api = MessagingApi(api_client)
        line_bot_api.reply_message_with_http_info(
            ReplyMessageRequest(
                reply_token=event.reply_token,
                messages=[TextMessage(text=reply_text)]
            )
        )

if __name__ == "__main__":
    # ngrok経由でアクセスするためローカルで起動
    app.run(host="0.0.0.0", port=5000, debug=True)
