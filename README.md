# Fichly

Plataforma para criar fichas de inscrição. A pessoa preenche um formulário (dados
do projeto, cor, logos, locais e turmas) e a Fichly gera a ficha pública sozinha,
sempre no mesmo modelo, mudando só as informações e a paleta de cores.

## O que tem
- Conta com e-mail e senha. Cada pessoa vê só as próprias fichas.
- Editor de ficha: nome, título (palavras entre `*asteriscos*` ficam na cor da ficha),
  subtítulo, benefícios, 2º destaque, próximos passos, cor, até 2 logos, idade mínima,
  restrição de e-mail, link personalizado, locais e turmas.
- Ficha pública em `/f/<link>` com os 4 passos (Início → Dados → Escolher → Revisão)
  e página de confirmação com protocolo.
- Paleta automática a partir da cor escolhida. Fundo e cartões continuam brancos.
  Cores muito claras são escurecidas um pouco para os textos continuarem legíveis.
- Controle de vagas: quando lota, a turma aparece como "Vagas esgotadas". Depois da
  data de encerramento a turma some da ficha sozinha.
- Bloqueio de CPF repetido na mesma turma.
- Painel: lista de inscritos com filtro e busca, exportação CSV (abre direto no
  Excel), QR Code, prévia no celular, abrir/fechar inscrições, duplicar e excluir.
- Editar a ficha a qualquer momento. As inscrições já feitas continuam ligadas às turmas.

## Planilha do Google (Dashboard e Lista de leads)
No editor de cada ficha há os campos **Código ou link da planilha**, **Aba do Dashboard**
e **Aba da Lista de leads** (aceitam o link da aba ou só o número do gid). Esses dados
podem ser mudados depois em "Editar ficha".
- Os links entram na **mensagem pronta** (QR Code + texto) da página da ficha.
- Cada nova inscrição é enviada para a aba da Lista de leads, uma linha por inscrição,
  com 19 colunas: Data, Protocolo, Nome, Gênero, CPF, Nascimento, Whatsapp, Email, CEP,
  Bairro, Local do Curso, Curso, Turma, Dias de Aula, Horário, Data de Início,
  Encerramento, Endereço do Curso e Como Conheceu.

Para ligar o envio automático (uma vez só, no Render):
1. Use a mesma conta de serviço do Google que você já usa no `gsheet_utils`
   (o arquivo `.json` de credenciais).
2. No Render, em Environment, crie `GOOGLE_CREDENTIALS_JSON` e cole o conteúdo
   inteiro do `.json`. Outra opção: em Secret Files, salve como `credentials.json`.
3. Em cada planilha, clique em Compartilhar e adicione o e-mail da conta de serviço
   como **Editor**. O editor da ficha mostra qual é esse e-mail.

Se a planilha falhar, a inscrição continua salva na Fichly. Na página da ficha aparece
o botão "Enviar pendentes" para mandar de novo.

## Rodar no computador
```bash
pip install -r requirements.txt
python app.py
```
Abra http://localhost:5000. Sem `DATABASE_URL`, os dados ficam em `fichly.db` (SQLite).

## Subir no Render
**Opção 1 — Blueprint (mais fácil):** suba esta pasta para um repositório no GitHub.
No Render, clique em **New → Blueprint** e escolha o repositório. O `render.yaml`
cria o serviço web e o banco Postgres e gera a `FLASK_SECRET_KEY`.

**Opção 2 — Manual:**
1. Crie um banco em **New → PostgreSQL** e copie a *Internal Database URL*.
2. Crie um **Web Service** apontando para o repositório:
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `gunicorn app:app` (ou `python app.py`)
3. Em *Environment*, adicione:
   - `DATABASE_URL` = a URL do banco
   - `FLASK_SECRET_KEY` = um texto longo e aleatório
   - `PYTHON_VERSION` = `3.12.7`

> ⚠️ Não use SQLite no Render: o disco do serviço é apagado a cada deploy, e com ele
> todas as fichas e inscrições. Use o Postgres. No plano grátis, o Postgres do Render
> expira depois de um tempo, então para uso real escolha um plano pago ou outro
> Postgres (Supabase, Neon) e cole a URL em `DATABASE_URL`.

## Estrutura
```
app.py                 rotas, banco, validações, geração da paleta
templates/
  editor.html          formulário de criação/edição da ficha
  ficha.html           ficha pública gerada (modelo fixo)
  ficha_confirmacao.html
  _ficha_estilo.html   CSS do modelo com as variáveis da paleta
  painel.html, detalhe.html, inscritos.html, auth.html, landing.html
static/painel.css      estilo do painel
render.yaml            configuração do Render
```
