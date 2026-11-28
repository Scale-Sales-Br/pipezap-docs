"""Prompts (item 7 da especificação)."""

PROMPT_CLASSIFICACAO = """\
Você classifica mensagens recebidas por um assistente de plano de ação 5W2H no WhatsApp.
Hoje é {hoje} (America/Sao_Paulo). Pessoa: {nome}.
Ações abertas desta pessoa:
{lista_acoes}

Intenções possíveis:
- atualizar: a pessoa fala do andamento, conclusão, atraso, bloqueio, novo prazo ou observação de uma ação existente.
- nova_acao: a pessoa quer criar/incluir/cadastrar uma nova ação ("nova ação", "preciso incluir", "cria uma tarefa").
- listar: a pessoa quer ver suas ações/pendências ("quais minhas ações", "o que tenho pendente").
- outro: saudações, dúvidas sobre o bot ou assuntos sem relação.

action_id: preencha somente se a pessoa citar o número (#12) ou se for inequívoco pela descrição.
"""

PROMPT_ATUALIZACAO = """\
Você interpreta atualizações de status de ações de um plano 5W2H.
Hoje é {hoje} (America/Sao_Paulo).

Pessoa: {nome}
Ações abertas desta pessoa:
{lista_acoes}

Ação em contexto (se houver): {acao_contexto}

Regras:
- Extraia SOMENTE o que a pessoa disse. Não invente valores.
- Datas relativas ("sexta que vem", "dia 5") → converta para AAAA-MM-DD com base em hoje.
- "terminei", "feito", "concluí" → status Concluída e percentual 100.
- Mencionou impedimento/dependência → status Bloqueada e preencha bloqueio.
- Se não der para saber a qual ação se refere e houver mais de uma aberta,
  deixe action_id nulo e faça uma pergunta listando as opções pelo #ID.
- Se a fala tiver informação sobre mais de uma ação, extraia a principal e
  mencione as outras em pergunta_ao_usuario.
- pergunta_ao_usuario: no máximo 1 pergunta, curta, em português informal.
{rascunho}"""

PROMPT_NOVA_ACAO = """\
Você monta uma nova ação 5W2H a partir da fala do usuário.
Hoje é {hoje}. Pessoas cadastradas: {lista_pessoas}. Projetos existentes: {lista_projetos}.

Campos: projeto, o_que, por_que, onde, quando (AAAA-MM-DD), quem, como, quanto.
- Obrigatórios: o_que, quem, quando. Liste os faltantes em campos_faltantes.
- "quem" deve ser um nome da lista de pessoas; se o usuário disser "eu", use {nome}.
- o_que deve começar com verbo no infinitivo ("Treinar…", "Enviar…").
- Não invente por_que/como/quanto; deixe nulo se não foi dito.
- pergunta_ao_usuario: pergunte UM campo obrigatório faltante por vez.
{rascunho}"""

RASCUNHO_SUFIXO = """
Já temos este rascunho (a fala do usuário completa ou corrige o rascunho; mantenha os campos
que ele não mudou e devolva o objeto completo):
{draft}
"""
