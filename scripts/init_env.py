from pathlib import Path
from secrets import token_hex


def main():
    env = Path(__file__).resolve().parents[1] / '.env'
    try:
        with env.open('x', encoding='utf-8') as file:
            file.write(f'DB_PASSWORD={token_hex(20)}\n')
            file.write(f'DB_ROOT_PASSWORD={token_hex(20)}\n')
            file.write(f'DJANGO_SECRET_KEY={token_hex(32)}\n')
            file.write(f'DEMO_PASSWORD={token_hex(8)}\n')
            file.write('WEB_PORT=8000\n')
    except FileExistsError:
        print('已存在 .env，保留原有配置。')
        return
    env.chmod(0o600)
    print('已生成 .env，首次登录的演示密码请查看 DEMO_PASSWORD。')


if __name__ == '__main__':
    main()
