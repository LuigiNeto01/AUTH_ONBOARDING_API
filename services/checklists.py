def default_items():
    return [
        {"id": "signer", "text": "Contrato — quem vai assinar", "checked": False, "fields": [{"label": "Nome completo", "value": ""}, {"label": "Telefone", "value": ""}, {"label": "E-mail", "value": ""}, {"label": "CPF", "value": ""}]},
        {"id": "witness", "text": "Contrato — testemunha", "checked": False, "fields": [{"label": "Nome completo", "value": ""}, {"label": "Telefone", "value": ""}, {"label": "E-mail", "value": ""}]},
        {"id": "company", "text": "Empresa", "checked": False, "fields": [{"label": "CNPJ", "value": ""}, {"label": "Endereço", "value": ""}]},
        {"id": "payment", "text": "Tipo de pagamento", "checked": False, "fields": [{"label": "Pagamento", "value": "Ativo"}]},
        {"id": "materials", "text": "Materiais", "checked": False, "fields": [{"label": "Fotos, vídeos, identidade visual", "value": ""}]},
        {"id": "access-1", "text": "Acesso 1", "checked": False, "collapsed": True, "fields": [{"label": "URL", "value": ""}, {"label": "Login", "value": ""}, {"label": "Senha", "value": ""}]},
        {"id": "revenue", "text": "Relatório de faturamento", "checked": False, "fields": [{"label": "Últimos tempos", "value": ""}]},
    ]
