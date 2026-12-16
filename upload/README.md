# youtube_upload.py

Envia um vídeo para o YouTube com a YouTube Data API v3. Por defeito o vídeo fica **privado**.

## Configuração (uma vez)

1. Em https://console.cloud.google.com cria um projeto e ativa a **YouTube Data API v3**.
2. **APIs & Services → OAuth consent screen**: tipo *External*, adiciona a tua conta Google em *Test users*.
3. **Credentials → Create credentials → OAuth client ID → Desktop app**. Descarrega o JSON e guarda-o como `upload/client_secret.json`.
4. Instala as dependências:
   ```bash
   python3 -m venv .venv && source .venv/bin/activate
   pip install -r upload/requirements.txt
   ```

No primeiro upload abre-se o browser para fazeres login. O token fica em `upload/token.json` (permissões 600). Os dois ficheiros estão no `.gitignore`.

## Uso

```bash
# validar sem fazer login nem upload
python upload/youtube_upload.py video.mp4 --title "Título" --dry-run

# upload privado com descrição do /yt-seo, tags e thumbnail
python upload/youtube_upload.py video.mp4 \
  --title "Título" \
  --description-file descricao.txt \
  --tags "aviação,a320,simulador" \
  --language pt-PT \
  --thumbnail thumb.jpg

# agendar publicação (fica privado até à hora indicada)
python upload/youtube_upload.py video.mp4 --title "Título" --publish-at 2026-12-20T18:00:00+00:00
```

`python upload/youtube_upload.py --help` mostra todas as opções.

## Limites a conhecer

- **Quota**: cada upload gasta ~1600 unidades das 10 000 diárias por defeito (≈6 uploads/dia).
- **Projeto não verificado**: a Google pode bloquear como privados os vídeos enviados por apps não auditadas. Para publicar como público/agendado pode ser necessário pedir a auditoria da API.
- **Modo "Testing"**: com o consent screen em *Testing*, o refresh token expira ao fim de 7 dias; o script pede novo login quando isso acontece.
- **Thumbnail**: só funciona com o canal verificado (telefone). Se falhar, o vídeo fica enviado e é mostrado um aviso.
