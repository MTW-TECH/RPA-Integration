# RPA-Integration

Robôs de integração (RPA) da Make the Way. Cada robô fica numa pasta própria, com o seu
`README.md`, `requirements.txt` e `tests/`.

| Pasta | Robô |
|-------|------|
| [`dominio/`](dominio/) | Domínio Escrita Fiscal (MDA) → Lev Notas: NF-e, NFS-e e CT-e |

Regras para todos os robôs:

- Senhas e tokens ficam fora do código (cofre do sistema ou Secrets Manager).
- Notas, fotos e logs têm dados de cliente e ficam fora do Git.
- Mudanças entram por branch e PR, com os testes do robô passando.
