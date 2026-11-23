/*
 * Copyright (c) 2026 Huawei Technologies Co., Ltd.
 * mcp-opengauss is licensed under Mulan PSL v2.
 * You can use this software according to the terms and conditions of the Mulan PSL v2.
 * You may obtain a copy of Mulan PSL v2 at:
 *          http://license.coscl.org.cn/MulanPSL2
 * THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND,
 * EITHER EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT,
 * MERCHANTABILITY OR FIT FOR A PARTICULAR PURPOSE.
 * See the Mulan PSL v2 for more details.
 */

package org.opengauss.migrationmcp;

import org.opengauss.migrationmcp.service.DatabaseService;
import org.opengauss.migrationmcp.service.MigrationService;
import org.springframework.ai.tool.ToolCallback;
import org.springframework.ai.tool.ToolCallbacks;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.annotation.Bean;

import java.util.List;

@SpringBootApplication
public class MigrationMcpApplication {

    public static void main(String[] args) {
        SpringApplication.run(MigrationMcpApplication.class, args);
    }

    @Bean
    public List<ToolCallback> getToolCallbacks(DatabaseService databaseService, MigrationService migrationService) {
        return List.of(ToolCallbacks.from(databaseService, migrationService));
    }
}
