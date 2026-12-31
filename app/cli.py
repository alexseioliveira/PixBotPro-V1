"""Comandos de manutenção: python -m app.cli <comando>"""
import argparse
import getpass
import sys

from sqlalchemy import delete, select

from app.db import new_session
from app.models import LoginSession, User
from app.routes.auth import bad_credentials_input, create_account
from app.security import audit, hash_password


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, text in (("criar-superadmin", "cria o dono da plataforma"), ("trocar-senha", "define nova senha"), ("desligar-2fa", "para quem perdeu o celular")):
        sub.add_parser(name, help=text).add_argument("email")
    args = parser.parse_args()
    email = args.email.strip().lower()
    with new_session() as db:
        user = db.scalars(select(User).where(User.email == email)).first()
        if (args.cmd == "criar-superadmin") == bool(user):
            sys.exit("Esse e-mail já existe." if user else "E-mail não encontrado.")
        if args.cmd != "desligar-2fa":
            password = getpass.getpass("Senha (mínimo 10 caracteres): ")
            if password != getpass.getpass("Repita a senha: "):
                sys.exit("As senhas não são iguais.")
            problem = bad_credentials_input(email, password)
            if problem:
                sys.exit(problem)
        if args.cmd == "criar-superadmin":
            user = create_account(db, "PixBot Pro", email, password, fee_exempt=True, max_bots=100, max_chats=500)
            user.is_superadmin = True
        elif args.cmd == "trocar-senha":
            user.password_hash = hash_password(password)
        else:
            user.totp_enabled, user.totp_secret_enc = False, None
        if args.cmd != "criar-superadmin":
            db.execute(delete(LoginSession).where(LoginSession.user_id == user.id))
        audit(db, "cli_" + args.cmd, email, account_id=user.account_id, user_id=user.id)
        db.commit()
    print("Pronto.")


if __name__ == "__main__":
    main()
